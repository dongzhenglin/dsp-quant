' Restart DSHQuant HARNESS on 127.0.0.1:3080 (detached, hidden; ASCII only, CRLF required)
Option Explicit
Dim fso, sh, here, repo, ps1
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)
repo = fso.GetParentFolderName(here)
ps1 = repo & "\scripts\restart_harness_3080.ps1"
If Not fso.FileExists(ps1) Then
  WScript.Echo "missing ps1: " & ps1
  WScript.Quit 3
End If
sh.Run "powershell -NoProfile -ExecutionPolicy Bypass -File " & Chr(34) & ps1 & Chr(34), 0, False
WScript.Quit 0
