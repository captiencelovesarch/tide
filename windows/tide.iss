; Inno Setup script for tide-setup.exe. Built by the windows workflow:
;   iscc /DAppVersion=2.3.0 windows\tide.iss
; Installs for the current user only, so there's no admin prompt. The
; wizard is just: desktop icon checkbox, install, "launch tide". tide's
; Windows build also runs it silently to update itself (updates.py).

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
; never change AppId: Windows uses it to match upgrades and the uninstaller
AppId={{33905D0B-91A5-4272-BBD6-5DE46BAC871A}
AppName=tide
AppVersion={#AppVersion}
AppVerName=tide {#AppVersion}
AppPublisher=tide
AppPublisherURL=https://github.com/captiencelovesarch/tide
AppSupportURL=https://github.com/captiencelovesarch/tide/issues
DefaultDirName={localappdata}\Programs\tide
DefaultGroupName=tide
PrivilegesRequired=lowest
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\build\windows\installer
OutputBaseFilename=tide-setup
SetupIconFile=tide.ico
UninstallDisplayIcon={app}\tide.exe
UninstallDisplayName=tide
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
; an upgrade closes a running tide first instead of failing on locked files
CloseApplications=force

[Tasks]
Name: "desktopicon"; Description: "Put a tide icon on the desktop"

[InstallDelete]
; clear the old version's files so an upgrade never mixes two builds
Type: filesandordirs; Name: "{app}\_internal"

[Files]
Source: "..\build\windows\dist\tide\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
; AppUserModelID matches what launch.py gives the running process, so the
; taskbar, and the media overlay's "tide" with its icon, find this shortcut
Name: "{autoprograms}\tide"; Filename: "{app}\tide.exe"; AppUserModelID: "tide.player"
Name: "{autodesktop}\tide"; Filename: "{app}\tide.exe"; Tasks: desktopicon; AppUserModelID: "tide.player"

[Run]
Filename: "{app}\tide.exe"; Description: "Open tide now"; Flags: nowait postinstall skipifsilent
; tide's own updater runs this silently as it quits; /RELAUNCH=1 (the
; toast's restart button) opens it again when the files are in place
Filename: "{app}\tide.exe"; Flags: nowait; Check: Relaunch

[Code]
const
  // tide's sign-in window runs on Microsoft Edge WebView2. Windows 11 has
  // it built in; Windows 10 usually has it too, but not always. This is
  // where Microsoft says to look for it, and its small online installer.
  WebView2Key = 'Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WebView2Url = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';

function Relaunch: Boolean;
begin
  Result := WizardSilent and (ExpandConstant('{param:RELAUNCH|0}') = '1');
end;

function HasVersion(RootKey: Integer; const Key: String): Boolean;
var
  Version: String;
begin
  Result := RegQueryStringValue(RootKey, Key, 'pv', Version)
    and (Version <> '') and (Version <> '0.0.0.0');
end;

function WebView2Installed: Boolean;
begin
  Result := HasVersion(HKLM32, WebView2Key) or HasVersion(HKCU, WebView2Key);
end;

procedure InstallWebView2;
var
  ResultCode: Integer;
begin
  try
    DownloadTemporaryFile(WebView2Url, 'MicrosoftEdgeWebview2Setup.exe', '', nil);
    Exec(ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe'), '/silent /install',
      '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  except
    Log('WebView2: ' + GetExceptionMessage);
  end;
  if (not WebView2Installed) and (not WizardSilent) then
    MsgBox('tide is installed, but its sign-in window needs Microsoft Edge WebView2, '
      + 'which could not be added just now. Search microsoft.com for "WebView2 Runtime", '
      + 'install it, then open tide.', mbInformation, MB_OK);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if (CurStep = ssPostInstall) and (not WebView2Installed) then
    InstallWebView2;
end;
