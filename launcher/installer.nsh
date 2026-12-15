; Added to electron-builder's NSIS script (package.json, build.nsis.include).
;
; The folder holding the program may also hold the user's RS Studio installation, with its
; projects (data\): the first 0.5.0-rc.6 setup let the user pick it. electron-builder's
; uninstaller, which every upgrade runs too, deletes its whole folder. So this one removes
; the program's own files only, and the setup never runs an old one in such a folder.

!macro removeProgramFiles DIR
  RMDir /r "${DIR}\resources"
  RMDir /r "${DIR}\locales"
  Delete "${DIR}\*.dll"
  Delete "${DIR}\*.pak"
  Delete "${DIR}\*.bin"
  Delete "${DIR}\*.dat"
  Delete "${DIR}\vk_swiftshader_icd.json"
  Delete "${DIR}\LICENSE.electron.txt"
  Delete "${DIR}\LICENSES.chromium.html"
  Delete "${DIR}\uninstallerIcon.ico"
  Delete "${DIR}\${APP_EXECUTABLE_FILENAME}"
  Delete "${DIR}\${UNINSTALL_FILENAME}"
!macroend

!macro customRemoveFiles
  SetOutPath $TEMP
  !insertmacro removeProgramFiles "$INSTDIR"
  RMDir "$INSTDIR" ; only when nothing else is left in it
!macroend

!ifndef BUILD_UNINSTALLER
  Var sharedFolder ; an earlier program folder that holds an installation

  ; Before the old uninstaller would run: forget it, and install elsewhere.
  !macro customInit
    ReadRegStr $R0 HKCU "${INSTALL_REGISTRY_KEY}" InstallLocation
    ${if} $R0 != ""
    ${andIf} $R0 != "$LocalAppData\Programs\${APP_FILENAME}"
      ${if} ${FileExists} "$R0\data\*.*"
      ${orIf} ${FileExists} "$R0\current.json"
        StrCpy $sharedFolder $R0
        DeleteRegKey HKCU "${UNINSTALL_REGISTRY_KEY}"
        DeleteRegKey HKCU "${INSTALL_REGISTRY_KEY}"
        Delete "$sharedFolder\${UNINSTALL_FILENAME}"
        StrCpy $INSTDIR "$LocalAppData\Programs\${APP_FILENAME}"
      ${endIf}
    ${endIf}
  !macroend

  ; After the running app was closed.
  !macro customInstall
    ${if} $sharedFolder != ""
      !insertmacro removeProgramFiles "$sharedFolder"
    ${endIf}
  !macroend
!endif
