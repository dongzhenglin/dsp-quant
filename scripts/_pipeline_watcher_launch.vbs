' DSHQuant pipeline_watcher launcher (hidden window) - HKCU\Run + DeckGuard use this file.
' ===========================================================================
' ASCII-ONLY BODY IS MANDATORY. Do NOT add Chinese / any non-ASCII comment here.
' Why: wscript decodes .vbs with the SYSTEM ANSI code page (936 on this box) while the
' file is stored as UTF-8 without BOM. A UTF-8 trail byte in 0x81..0xFE immediately
' before an LF (0x0A) is consumed as one DBCS character, so that newline DISAPPEARS and
' the next line merges into the comment. Measured on the pre-fix file: comments ending in
' U+3002 IDEOGRAPHIC FULL STOP (E3 80 82) and U+FF09 FULLWIDTH RIGHT PARENTHESIS
' (EF BC 89) each swallowed the following newline, so
' 'Set fso = CreateObject(...)' became part of a comment and the next line failed with
' "Microsoft VBScript runtime error: Object required: 'fso'" (0x800A01A8).
' Rule: English comments + CRLF endings. Guard: validation\test_launcher_vbs.py.
' ===========================================================================
' Repo root is derived from this script's own location (<repo>\scripts\ -> up two levels),
' so moving or copying the checkout never needs an edit here (R45: no hard-coded root).
' Callers: scripts\install_tasks.py (cmd_startup -> HKCU\Run value DSHQuant-PipelineWatcher,
' wscript.exe "<this file>") and deck\ensure_deck.py (WATCHER_VBS, subprocess wscript.exe).
' Exit codes: 2 = python missing, 3 = scripts\pipeline_watcher.py missing.
Option Explicit
Dim fso, sh, repo, py, w
Set fso = CreateObject("Scripting.FileSystemObject")
repo = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
py = repo & "\.venv\Scripts\python.exe"
w = repo & "\scripts\pipeline_watcher.py"
If Not fso.FileExists(py) Then WScript.Quit 2
If Not fso.FileExists(w) Then WScript.Quit 3
Set sh = CreateObject("WScript.Shell")
sh.Run Chr(34) & py & Chr(34) & " " & Chr(34) & w & Chr(34), 0, False
