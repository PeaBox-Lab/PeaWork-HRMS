# Country payroll engines (2026)

Payroll is selected by the employee's effective country (employee record, then
legal entity, then organisation default). `peawork/payroll_engines.py` keeps one
engine per jurisdiction rather than forcing all countries through a single
calculator. Every number comes from an effective-dated
`StatutoryRuleVersion.rates` JSON document, never from Python constants.

## Engine coverage

| Engine | Countries | What it models | Filings |
|---|---|---|---|
| `gb_paye` | GB | PAYE bands, tapered personal allowance, Class 1 NI | FPS, P60, P45 |
| `de_lohnsteuer` | DE | Lohnsteuer classes A1–A6/W, church tax, social insurance | DEUV |
| `us_federal` | US | Federal withholding, FICA, FUTA, SUTA | 941, 940, W-2 |
| `generic` | IN and all others | Configured flat/ceiling rules (PF/ESI/PT/TDS and custom) | — |
| `region_pack` | CN, JP, FR, RU, IT, BR | Preview lines from the top-10 region pack | — |

`/api/v1/metadata/payroll-engines` reports the active engines and capabilities;
`/api/v1/metadata/countries/{code}` includes the selected engine for each
country.

## US federal engine

`StatutoryRuleType` gained `futa` and `suta`, so US rules are versioned like any
other statutory rule. `reference_rule_templates("US")` ships reference rates for:

- **Federal income tax** — single-filer bands, standard deduction, optional
  dependents (`dependents` × `dependent_amount`). State/local income tax, W-4
  credits and other filing statuses stay as custom rules and flow through the
  generic path.
- **FICA** (`social_security`) — component list with employee/employer rates and
  optional annual `ceiling` (Social Security wage base) or `floor` (Additional
  Medicare). Components are emitted as separate contribution lines.
- **FUTA/SUTA** — employer-only unemployment taxes with wage ceilings. The SUTA
  default is a reference rate; replace it with the employer's real state
  experience rate.

All annual figures are divided by the pay period count derived from the
frequency, and amounts use the application's standard half-up cent rounding.

Filing descriptions follow the same pattern as GB/DE: `filings_for(...)` returns
a quarterly 941 (with per-payslip totals), plus W-2 and 940 at year end or on
termination. `submission_for_filing(...)` produces an IRS EFS-shaped payload for
941/940 and a PDF export description for W-2. **No live IRS/SSA submission is
implemented** — an e-file account, EIN and authorised official signature are
still required.

## Pack-backed preview engine

For CN, JP, FR, RU, IT and BR there is no dedicated rule engine yet. If the
organisation has configured statutory rules for that country, they take
precedence and are computed with the established flat/ceiling semantics. If no
rules exist, `RegionPackEngine` emits clearly-labelled preview lines:

- `income_tax` from the pack's simplified annual brackets;
- one contribution per pack `SocialContribution` (pension, health, housing,
  unemployment, etc.) with employee/employer amounts;
- a warning stating the figures are simplified planning defaults.

These previews keep new countries usable for demos and planning without implying
reviewed legal rates. Production payroll requires a payroll professional to
load versioned rules for the relevant tax year.

## Year-to-date earnings/tax ledger

Finalizing a payroll run accrues its payslips into an org-scoped, currency-keyed
YTD ledger (`peawork.services.ytd`, [`YTD_LEDGER.md`](YTD_LEDGER.md)). The ledger tracks
gross, taxable/non-taxable earnings, employee tax, employee/employer
contributions, net pay and payslip counts per employee per tax year; it is
accrued once, is idempotent, rebuildable, and feeds annual filings (W-2, P60,
941/940) via `/api/v1/ytd/*` and `annual_totals_for_filing`. Note this records
annual totals; it does not yet feed actual prior-period YTD back into per-period
statutory calculations such as Social Security wage-base ceilings, which still
annualize the current period.

## Multi-currency payroll and FX

Each payroll run has its own `currency`. Compensation is computed in the
employee's currency and converted into the run currency using the latest
`ExchangeRate` effective on or before the period end date. Rates are
organisation-scoped, audited rows (`peawork/services/fx.py`) and can be managed
through `/api/v2/fx/rates` (admin only) and inspected/resolved with
`/api/v2/fx/rate` and `/api/v2/fx/convert`.

Resolution is deterministic and never assumes 1:1:

1. an exact `base/quote` rate;
2. the inverse of an exact `quote/base` rate;
3. a two-hop cross rate through a pivot currency present in the organisation's
   table (USD, EUR and INR preferred).

If no path exists, preview and processing fail with a clear error. An identity
conversion records no FX rate. Payslips store `source_currency` and `fx_rate`,
and payout totals are rounded half-up to cents in the run currency. FX rates are
data, not bundled constants — the organisation is responsible for recording
reviewed rates for each pay date.

## Limitations

- No jurisdiction's rates are filing-ready; all bundled numbers are planning
  defaults.
- Annual filings source totals from the YTD earnings/tax ledger (see
  [YTD_LEDGER.md](YTD_LEDGER.md)); a full-period view still requires the
  finalized runs for the year to be present in the ledger.
- Sub-national taxes, regional funds, collective agreements, tax credits and
  filing-status variants are not modelled unless expressed as custom rules.
