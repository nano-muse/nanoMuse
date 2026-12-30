; These two hooks replace electron-builder's handleUninstallResult. Preserve
; its distinction between a missing old uninstaller (repair in place) and
; one that ran but failed (stop without overwriting the existing install).
!macro nmBeforeCopy
  ${If} ${Errors}
    DetailPrint "Could not start the old uninstaller."
  ${ElseIf} $R0 != 0
    MessageBox MB_OK|MB_ICONEXCLAMATION "$(uninstallFailed): $R0" /SD IDOK
    SetErrorLevel 2
    Quit
  ${EndIf}

  ; All-users setup also removes a previous per-user copy. Wait until the
  ; last uninstall check so it cannot remove the marker before copying.
  ${If} $installMode != "all"
  ${OrIf} $rootKey_uninstallResult == "HKEY_CURRENT_USER"
    ClearErrors
    CreateDirectory "$INSTDIR\.nanomuse-installing"
    ${If} ${Errors}
      SetErrorLevel 2
      MessageBox MB_OK|MB_ICONSTOP "$(decompressionFailed)" /SD IDOK
      Quit
    ${EndIf}
  ${EndIf}
!macroend

!macro customUnInstallCheck
  !insertmacro nmBeforeCopy
!macroend

!macro customUnInstallCheckCurrentUser
  !insertmacro nmBeforeCopy
!macroend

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
    RMDir "$INSTDIR\.nanomuse-installing"
    IfErrors nmFailed
!macroend
