#ifndef AppName
  #define AppName "Audio Transcriber"
#endif
#ifndef AppVersion
  #define AppVersion "1.0.2"
#endif
#ifndef BundleCompression
  #define BundleCompression "lzma2"
#endif
#ifndef AppId
  #define AppId "{{3E0FB1F0-E39B-47B2-86F8-A99EB0495727}"
#endif
#ifndef DesktopDir
  #define DesktopDir "{userdesktop}"
#endif
#ifndef BundleDir
  #define BundleDir "..\dist\Audio Transcriber"
#endif
#if !FileExists(BundleDir + "\Audio Transcriber.exe") || !FileExists(BundleDir + "\audio-transcriber-worker.exe")
  #error Build the complete PyInstaller bundle before compiling the installer.
#endif

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=lai-derek
AppPublisherURL=https://github.com/lai-derek/audio-transcriber
AppSupportURL=https://github.com/lai-derek/audio-transcriber/issues
AppUpdatesURL=https://github.com/lai-derek/audio-transcriber/releases
AppMutex=Local\AudioTranscriberRunning-v1
CloseApplications=no
RestartApplications=no
LicenseFile=..\LICENSE
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
AllowNoIcons=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
OutputDir=..\dist\installer
OutputBaseFilename=audio-transcriber-{#AppVersion}-windows-x64
UninstallDisplayIcon={app}\Audio Transcriber.exe
Compression={#BundleCompression}
SolidCompression=yes

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"; GroupDescription: "Shortcuts:"

[Files]
Source: "{#BundleDir}\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs

[Icons]
Name: "{#DesktopDir}\{#AppName}"; Filename: "{app}\Audio Transcriber.exe"; Tasks: desktopicon
Name: "{group}\{#AppName}"; Filename: "{app}\Audio Transcriber.exe"
Name: "{group}\Getting started"; Filename: "{app}\_internal\help\GettingStarted.html"

; Replace executables and shortcuts belonging to the previous product name.
#if AppName == "Audio Transcriber"
[InstallDelete]
Type: files; Name: "{app}\NPU Scribe.exe"
Type: files; Name: "{app}\npu-scribe-worker.exe"
Type: files; Name: "{userprograms}\NPU Scribe\NPU Scribe.lnk"
Type: files; Name: "{userprograms}\NPU Scribe\Getting started.lnk"
Type: files; Name: "{userstartup}\NPU Scribe.lnk"
Type: files; Name: "{userstartup}\{#AppName}.lnk"
#endif

; Installing over 0.3.0 would otherwise keep PySide6 6.11's FFmpeg 7.1 DLLs beside
; the current ones, which the published library sources no longer match.
[InstallDelete]
Type: files; Name: "{app}\_internal\PySide6\avcodec-61.dll"
Type: files; Name: "{app}\_internal\PySide6\avformat-61.dll"
Type: files; Name: "{app}\_internal\PySide6\avutil-59.dll"
Type: files; Name: "{app}\_internal\PySide6\swresample-5.dll"
Type: files; Name: "{app}\_internal\PySide6\swscale-8.dll"
; Package metadata from 0.3.0's OpenVINO 2026.4.0; each folder is removed by its exact name.
Type: filesandordirs; Name: "{app}\_internal\openvino-2026.4.0.dist-info"
Type: filesandordirs; Name: "{app}\_internal\openvino_genai-2026.4.0.0.dist-info"
Type: filesandordirs; Name: "{app}\_internal\openvino_tokenizers-2026.4.0.0.dist-info"
; And from 1.0.1's OpenVINO 2026.4.1.
Type: filesandordirs; Name: "{app}\_internal\openvino-2026.4.1.dist-info"
Type: filesandordirs; Name: "{app}\_internal\openvino_genai-2026.4.1.0.dist-info"
Type: filesandordirs; Name: "{app}\_internal\openvino_tokenizers-2026.4.1.0.dist-info"

[Run]
Filename: "{app}\Audio Transcriber.exe"; Description: "Launch Audio Transcriber"; Flags: postinstall nowait skipifsilent

; Uninstall removes tracked installation files only. Do not recursively delete
; {app}: a user may have placed a library or other personal files there.

#if AppName == "Audio Transcriber"
[Code]
const
  RunKey = 'Software\Microsoft\Windows\CurrentVersion\Run';
  RunEntry = 'AudioTranscriber';

var
  MigrateStartup: Boolean;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    MigrateStartup := FileExists(ExpandConstant('{userstartup}\{#AppName}.lnk'));
  if (CurStep = ssPostInstall) and MigrateStartup and
     not RegValueExists(HKCU, RunKey, RunEntry) then
    RegWriteStringValue(HKCU, RunKey, RunEntry,
      '"' + ExpandConstant('{app}\Audio Transcriber.exe') + '" --tray');
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usPostUninstall then
    RegDeleteValue(HKCU, RunKey, RunEntry);
end;
#endif
