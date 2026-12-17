' Starts the given WSL distribution without a window and keeps it running.
' Docker starts with WSL (systemd) and then starts every container whose restart policy asks for it.
' Usage: wscript.exe keep-wsl-running.vbs <distribution>
If WScript.Arguments.Count <> 1 Then WScript.Quit 1
CreateObject("WScript.Shell").Run "wsl.exe -d " & WScript.Arguments(0) & " --exec sleep infinity", 0, False
