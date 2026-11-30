' Start PeaWork HRMS without showing a console or PowerShell window.
' The desktop shortcut targets wscript.exe with this script, so no cmd prompt
' flashes on screen. All server output is redirected by peawork_server.ps1.
Option Explicit

Dim shell, fso, root, command

Set shell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")

' This file lives in <root>\scripts; go up one level to the application root.
root = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))

command = "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass " _
        & "-WindowStyle Hidden -File """ & root & "\scripts\peawork_server.ps1"" -Action Start"

shell.CurrentDirectory = root
shell.Run command, 0, False
