' DSHQuant deck_server detached launcher (hidden window; ASCII only, CRLF required)
Option Explicit
Dim fso, sh, here, repo, py, srv, logf
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)
repo = fso.GetParentFolderName(here)
py = repo & "\.venv\Scripts\python.exe"
srv = repo & "\deck\deck_server.py"
If Not fso.FileExists(py) Then
  WScript.Echo "missing python: " & py
  WScript.Quit 2
End If
If Not fso.FileExists(srv) Then
  WScript.Echo "missing script: " & srv
  WScript.Quit 2
End If
sh.CurrentDirectory = repo
sh.Environment("PROCESS")("LWQUANT_CACHE_DIR") = repo & "\data"
sh.Environment("PROCESS")("NO_PROXY") = "*"
sh.Environment("PROCESS")("PYTHONUTF8") = "1"
sh.Environment("PROCESS")("PYTHONIOENCODING") = "utf-8"
logf = repo & "\logs\deck.out.log"
sh.Run "cmd /c " & Chr(34) & Chr(34) & py & Chr(34) & " " & Chr(34) & srv & Chr(34) & " >> " & Chr(34) & logf & Chr(34) & " 2>&1" & Chr(34), 0, False
WScript.Quit 0
