' APKverse launcher - double-click to start the hub with NO terminal window.
' The hub runs hidden in the background and opens your browser at
' http://localhost:8799 automatically (see run.ps1).
' Use stop-apkverse.bat (or Task Manager) to quit it when done.
' First-ever run: use run.bat once instead first, so setup progress is visible.
Option Explicit
Dim fso, dir, shell
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
Set shell = CreateObject("Wscript.Shell")
shell.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File """ & dir & "\run.ps1""", 0, False
