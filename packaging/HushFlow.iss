#define MyAppName "HushFlow"
#ifndef MyAppVersion
  #define MyAppVersion "2.2.0"
#endif
#define MyAppPublisher "HushFlow"
#define MyAppURL "https://github.com/Sabarixx/HushFlow"
#define MyAppExeName "HushFlow.exe"

[Setup]
AppId={{B4A83F2D-7F12-4A9E-9C35-8D11E90A4B21}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}
AppPublisherURL={#MyAppURL}
AppSupportURL={#MyAppURL}/issues
AppUpdatesURL={#MyAppURL}/releases
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
DefaultDirName={localappdata}\Programs\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableWelcomePage=yes
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
DisableFinishedPage=yes
PrivilegesRequired=lowest
OutputDir=..\dist
OutputBaseFilename=HushFlow-Setup-{#MyAppVersion}
SetupIconFile=..\assets\hushflow.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
UninstallDisplayName={#MyAppName}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes
RestartApplications=no

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "..\dist\HushFlow\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"

[InstallDelete]
; Clean up legacy prototype shortcuts from prior dev setup
Type: files; Name: "{userdesktop}\WhisperFlow Studio.lnk"
Type: files; Name: "{userdesktop}\WhisperFlow.lnk"
Type: files; Name: "{userdesktop}\Start WhisperFlow (Local AI).lnk"
Type: files; Name: "{userdesktop}\Stop WhisperFlow.lnk"
Type: files; Name: "{userstartup}\WhisperFlow.lnk"

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#StringChange(MyAppName, '&', '&&')}}"; Flags: nowait skipifsilent

[UninstallRun]
Filename: "{app}\{#MyAppExeName}"; Parameters: "--stop"; Flags: runhidden waituntilterminated; RunOnceId: "StopHushFlowEngine"

[Code]
const
  WebView2ClientGuid = '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';
  WebView2BootstrapUrl = 'https://go.microsoft.com/fwlink/p/?LinkId=2124703';

function HasWebView2Key(const RootKey: Integer; const SubKey: String): Boolean;
var
  Ver: String;
begin
  Result := RegQueryStringValue(RootKey, SubKey, 'pv', Ver) and (Ver <> '') and (Ver <> '0.0.0.0');
end;

function IsWebView2Installed(): Boolean;
begin
  Result :=
    HasWebView2Key(HKLM, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\' + WebView2ClientGuid) or
    HasWebView2Key(HKLM, 'SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\' + WebView2ClientGuid) or
    HasWebView2Key(HKCU, 'SOFTWARE\Microsoft\EdgeUpdate\Clients\' + WebView2ClientGuid);
end;

procedure StopRunningHushFlow();
var
  ExePath: String;
  ResultCode: Integer;
begin
  ExePath := ExpandConstant('{app}\{#MyAppExeName}');
  if FileExists(ExePath) then
  begin
    Exec(ExePath, '--stop', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  end;
  Exec(ExpandConstant('{sys}\taskkill.exe'), '/F /IM HushFlow.exe /IM whisper-server.exe /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(250);
end;

procedure EnsureWebView2Runtime();
var
  BootstrapperPath: String;
  ResultCode: Integer;
begin
  if IsWebView2Installed() then
    Exit;

  BootstrapperPath := ExpandConstant('{tmp}\MicrosoftEdgeWebview2Setup.exe');
  try
    DownloadTemporaryFile(WebView2BootstrapUrl, 'MicrosoftEdgeWebview2Setup.exe', '', nil);
    if FileExists(BootstrapperPath) then
      Exec(BootstrapperPath, '/silent /install', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  except
    // Continue gracefully if offline; Windows 11 ships WebView2 natively and Windows 10 users can install later.
    Log('WebView2 runtime bootstrap skipped: ' + GetExceptionMessage);
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  StopRunningHushFlow();
  EnsureWebView2Runtime();
  Result := '';
end;
