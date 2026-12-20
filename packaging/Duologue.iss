; Inno Setup script for per-user Windows 11 x64 standard installer & upgrade.
; Build with: iscc /DDistDir="dist\<stamp>\Duologue" /DAppVersion="1.2.0" packaging\Duologue.iss
#ifndef AppVersion
  #define AppVersion "1.2.0"
#endif
#ifndef DistDir
  #define DistDir "..\dist\Duologue"
#endif

[Setup]
AppId={{8D6B5E3C-4A2E-4E7D-9B42-81A1A032C0F1}
AppName=Duologue
AppVersion={#AppVersion}
AppPublisher=Shane Chang
AppPublisherURL=https://duologue-meeting.vercel.app/
DefaultDirName={localappdata}\Programs\Duologue
DefaultGroupName=Duologue
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\dist\installer
OutputBaseFilename=Duologue-Setup-{#AppVersion}-x64
SetupIconFile=..\assets\icon.ico
Compression=lzma2/ultra64
SolidCompression=yes
WizardStyle=modern
CloseApplications=yes

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"
Name: "chinesesimplified"; MessagesFile: "compiler:Languages\ChineseSimplified.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#DistDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\Duologue"; Filename: "{app}\Duologue.exe"
Name: "{autodesktop}\Duologue"; Filename: "{app}\Duologue.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\Duologue.exe"; Description: "{cm:LaunchProgram,Duologue}"; Flags: nowait postinstall skipifsilent
