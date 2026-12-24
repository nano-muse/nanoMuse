; electron-builder calls this after copying the extracted tree, but before
; registration and --force-run. A successful CopyFiles can still have copied
; a partial staging directory. Never launch that tree.
!macro customFiles_x64
  StrCpy $R2 0
  nmVerify:
    ; electron-builder adds elevate.exe to the archive after the afterPack hook.
    IfFileExists "$INSTDIR\resources\elevate.exe" 0 nmIncomplete
    !include /CHARSET=UTF8 "${PROJECT_DIR}\dist\windows-payload.nsh"
    Goto nmVerified
  nmIncomplete:
    StrCmp $R2 0 0 nmFailed
    StrCpy $R2 1
    ; Free the staging copy, then restore from the same embedded archive once.
    RMDir /r "$PLUGINSDIR\7z-out"
    SetOutPath "$INSTDIR"
    Nsis7z::Extract "$PLUGINSDIR\app-64.7z"
    Goto nmVerify
  nmFailed:
    SetErrorLevel 2
    MessageBox MB_OK|MB_ICONSTOP "$(decompressionFailed)" /SD IDOK
    Quit
  nmVerified:
    ClearErrors
!macroend
