Unicode true
ManifestDPIAware true
RequestExecutionLevel admin
Name "Labtender"
OutFile "${OUTPUT}"
InstallDir "$PROGRAMFILES64\Labtender"
BrandingText "Labtender ${VERSION}"
SetCompressor /SOLID lzma
VIProductVersion "${VERSION}.0"
VIAddVersionKey "ProductName" "Labtender"
VIAddVersionKey "FileDescription" "Labtender Windows Setup"
VIAddVersionKey "ProductVersion" "${VERSION}"
VIAddVersionKey "FileVersion" "${VERSION}.0"
VIAddVersionKey "LegalCopyright" "Labtender contributors"

!include "MUI2.nsh"
!include "x64.nsh"
!include "WinVer.nsh"
!define REGKEY "Software\Microsoft\Windows\CurrentVersion\Uninstall\Labtender"
!define TRAY "LabtenderTray-${VERSION}.exe"
!define RUNKEY "Software\Microsoft\Windows\CurrentVersion\Run"
!define MUI_ICON "mark.ico"
!define MUI_UNICON "mark.ico"
!define MUI_ABORTWARNING
!define MUI_WELCOMEPAGE_TITLE "安装 Labtender"
!define MUI_WELCOMEPAGE_TEXT "在这台电脑上运行实验室看板，连接局域网中的 3D 打印机、照片打印机和其他设备。$\r$\n$\r$\n同一局域网的主机可直接配对，跨网络可使用 Tailscale。只有双方确认后才会共享设备。$\r$\n$\r$\n升级前请确认打印机空闲，文件传输结束，且没有待确认的开印操作。安装会重启看板服务，保留已有配置、打印历史和队列。"
!insertmacro MUI_PAGE_WELCOME
!insertmacro MUI_PAGE_INSTFILES
!define MUI_FINISHPAGE_TITLE "Labtender 已就绪"
!define MUI_FINISHPAGE_TEXT "从开始菜单打开 Labtender，或访问 http://127.0.0.1:8080/。$\r$\n$\r$\n在双方的「选项 → 网络拓扑 → 本机 → 共享实验室」开启发现，核对配对码。局域网直连请使用可信的专用网络。"
!define MUI_FINISHPAGE_RUN
!define MUI_FINISHPAGE_RUN_TEXT "打开 Labtender"
!define MUI_FINISHPAGE_RUN_FUNCTION OpenDashboard
!insertmacro MUI_PAGE_FINISH
!define MUI_UNCONFIRMPAGE_TEXT_TOP "卸载会移除 Labtender 服务、应用和专用防火墙规则。主机配置、配对、照片、归档和队列仍会保留在受保护的 data 文件夹中。"
!insertmacro MUI_UNPAGE_CONFIRM
!insertmacro MUI_UNPAGE_INSTFILES
!insertmacro MUI_LANGUAGE "SimpChinese"

Function OpenDashboard
  ExecShell "open" "http://127.0.0.1:8080/#settings"
FunctionEnd

!macro maintenance stage action
  nsExec::ExecToStack /TIMEOUT=300000 '"$INSTDIR\${stage}\python.exe" -I -B -X utf8 "$INSTDIR\${stage}\bootstrap.py" ${action}'
  Pop $0
  Pop $1
  DetailPrint "$1"
  WriteINIStr "$INSTDIR\setup.ini" "actions" "${action}" "$0 $1"
!macroend

!macro move from to fail
  ; Defender and the process that just exited may briefly hold a file.
  StrCpy $3 0
  move_${from}_${to}:
    ClearErrors
    Rename "$INSTDIR\${from}" "$INSTDIR\${to}"
    IfErrors 0 moved_${from}_${to}
    IntOp $3 $3 + 1
    Sleep 300
    IntCmp $3 25 0 move_${from}_${to} 0
    WriteINIStr "$INSTDIR\setup.ini" "actions" "${from} to ${to}" "failed"
    Goto ${fail}
  moved_${from}_${to}:
!macroend

!macro location
  SetRegView 64
  SetShellVarContext all
  StrCpy $INSTDIR "$PROGRAMFILES64\Labtender"
!macroend

!macro guardInstaller
  ; Serialise manual setup, automatic setup and uninstall across Windows sessions.
  System::Call 'kernel32::CreateMutexW(p 0, i 0, w "Global\Labtender.Setup") p .r0 ?e'
  Pop $1
  ${If} $0 == 0
  ${OrIf} $1 == 183
    MessageBox MB_OK|MB_ICONSTOP "另一项安装或卸载正在进行，请稍后再试。" /SD IDOK
    SetErrorLevel 8
    Abort
  ${EndIf}
!macroend

Function un.onInit
  !insertmacro guardInstaller
FunctionEnd

Function .onInit
  !insertmacro guardInstaller
  ${IfNot} ${RunningX64}
  ${OrIfNot} ${AtLeastWin10}
    MessageBox MB_OK|MB_ICONSTOP "需要支持 x64 应用的 Windows 10 或更高版本。" /SD IDOK
    SetErrorLevel 3
    Abort
  ${EndIf}
FunctionEnd

Section "Labtender"
  !insertmacro location
  SetOutPath "$INSTDIR"
  ; Limit staging cleanup to directories created by this installer.
  IfFileExists "$INSTDIR\.labtender" owned
  IfFileExists "$INSTDIR\next\*.*" occupied
  IfFileExists "$INSTDIR\previous\*.*" occupied
  IfFileExists "$INSTDIR\app\*.*" occupied
  ClearErrors
  WriteINIStr "$INSTDIR\.labtender" "setup" "product" "Labtender"
  IfErrors occupied
  owned:
  ReadINIStr $1 "$INSTDIR\.labtender" "setup" "product"
  StrCmp $1 "Labtender" 0 occupied
  IfFileExists "$INSTDIR\app\*.*" 0 recover
    IfFileExists "$INSTDIR\app\bootstrap.py" unpack occupied
  recover:
  IfFileExists "$INSTDIR\previous\bootstrap.py" 0 unpack
  ClearErrors
  Rename "$INSTDIR\previous" "$INSTDIR\app"
  IfErrors occupied
  Goto unpack
  occupied:
    MessageBox MB_OK|MB_ICONSTOP "安装目录含有其他程序，请检查后重试。" /SD IDOK
    SetErrorLevel 4
    Abort
  unpack:
  RMDir /r "$INSTDIR\next"
  SetOutPath "$INSTDIR\next"
  File /r "${IMAGE}/*"
  SetOutPath "$INSTDIR"
  !insertmacro maintenance next prepare
  StrCmp $0 "0" switch
  MessageBox MB_OK|MB_ICONSTOP "无法准备看板。请确认打印机空闲、没有文件传输或待确认操作，并检查端口 8080、8081。$\r$\n$1" /SD IDOK
  RMDir /r "$INSTDIR\next"
  SetErrorLevel 5
  Abort

  switch:
  RMDir /r "$INSTDIR\previous"
  IfFileExists "$INSTDIR\app\bootstrap.py" 0 activate
  !insertmacro move app previous restore
  activate:
  !insertmacro move next app restore
  !insertmacro maintenance app install
  StrCmp $0 "0" ready
  !insertmacro move app next failed
  restore:
  StrCpy $2 "$1"
  IfFileExists "$INSTDIR\previous\bootstrap.py" 0 restart
    !insertmacro move previous app failed
  restart:
  IfFileExists "$INSTDIR\app\bootstrap.py" 0 failed
  !insertmacro maintenance app install
  failed:
  MessageBox MB_OK|MB_ICONSTOP "未能启动 Labtender，请检查安装详情和服务状态。已有数据保留。$\r$\n$2" /SD IDOK
  SetErrorLevel 6
  Abort

  ready:
  Delete "$INSTDIR\setup.ini"
  RMDir /r "$INSTDIR\previous"
  WriteUninstaller "$INSTDIR\Uninstall.exe"
  WriteRegStr HKLM "${REGKEY}" "DisplayName" "Labtender"
  WriteRegStr HKLM "${REGKEY}" "DisplayVersion" "${VERSION}"
  WriteRegStr HKLM "${REGKEY}" "DisplayIcon" "$INSTDIR\app\mark.ico"
  WriteRegStr HKLM "${REGKEY}" "InstallLocation" "$INSTDIR"
  WriteRegStr HKLM "${REGKEY}" "UninstallString" '"$INSTDIR\Uninstall.exe"'
  WriteRegDWORD HKLM "${REGKEY}" "NoModify" 1
  WriteRegDWORD HKLM "${REGKEY}" "NoRepair" 1
  ; Keep the interactive process outside app so it cannot lock a service upgrade.
  SetOutPath "$INSTDIR"
  SetOverwrite off
  File /oname=${TRAY} "${TRAYFILE}"
  SetOverwrite on
  WriteRegStr HKLM "${RUNKEY}" "LabtenderTray" '"$INSTDIR\${TRAY}"'
  CreateShortcut "$SMPROGRAMS\Labtender 托盘.lnk" "$INSTDIR\${TRAY}" "" "$INSTDIR\app\mark.ico"
  IfSilent +2
    Exec '"$WINDIR\explorer.exe" "$SMPROGRAMS\Labtender 托盘.lnk"'
  CreateShortcut "$SMPROGRAMS\Labtender.lnk" "$WINDIR\explorer.exe" "http://127.0.0.1:8080/" "$INSTDIR\app\mark.ico" 0 SW_SHOWNORMAL "" "Labtender"
SectionEnd

Section "Uninstall"
  !insertmacro location
  SetOutPath "$INSTDIR"
  !insertmacro maintenance app remove
  StrCmp $0 "0" +4
  MessageBox MB_OK|MB_ICONSTOP "未能停止看板服务，请查看卸载详情。" /SD IDOK
  SetErrorLevel 7
  Abort
  DeleteRegValue HKLM "${RUNKEY}" "LabtenderTray"
  Delete "$SMPROGRAMS\Labtender 托盘.lnk"
  Delete /REBOOTOK "$INSTDIR\LabtenderTray-*.exe"
  Delete "$SMPROGRAMS\Labtender.lnk"
  DeleteRegKey HKLM "${REGKEY}"
  RMDir /r "$INSTDIR\app"
  RMDir /r "$INSTDIR\previous"
  RMDir /r "$INSTDIR\next"
  Delete "$INSTDIR\setup.ini"
  Delete "$INSTDIR\Uninstall.exe"
  Delete "$INSTDIR\.labtender"
  Delete "$INSTDIR\network\update.key"
  Delete "$INSTDIR\LabtenderUpdate.exe"
  Delete "$INSTDIR\network\status.json"
  Delete "$INSTDIR\network\status.tmp"
  RMDir "$INSTDIR\network"
  ; The private data folder is intentionally never removed.
SectionEnd
