' Executa iniciar_servidor.cmd sem abrir janela (usado na inicializacao do Windows).
Set fso = CreateObject("Scripting.FileSystemObject")
pasta = fso.GetParentFolderName(WScript.ScriptFullName)
CreateObject("WScript.Shell").Run """" & pasta & "\iniciar_servidor.cmd""", 0, False
