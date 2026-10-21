; Inno Setup script for the Pentatune Windows installer.
; Built in CI (.github/workflows/release.yml) from the PyInstaller one-folder output:
;   pyinstaller packaging/tsmec.spec --noconfirm
;   ISCC /DAppVersion=0.1.0 /O<output dir> packaging\windows\pentatune.iss
; Installs per user by default (no admin prompt); the dialog offers an all-users install.
; AppId is the installer's stable identity, so a newer setup upgrades in place. Never change it.

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif

[Setup]
AppId={{43171F6B-5093-437C-8B2E-65E172C7CF06}
AppName=Pentatune
AppVersion={#AppVersion}
AppVerName=Pentatune {#AppVersion}
AppPublisher=WarlockSyno
AppPublisherURL=https://github.com/WarlockSyno/Pentatune
DefaultDirName={autopf}\Pentatune
DefaultGroupName=Pentatune
DisableProgramGroupPage=yes
OutputBaseFilename=Pentatune-{#AppVersion}-windows-setup
SetupIconFile=..\pentatune.ico
UninstallDisplayIcon={app}\pentatune.exe
LicenseFile=..\..\LICENSE
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; Flags: unchecked

[Files]
Source: "..\..\dist\pentatune\*"; DestDir: "{app}"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\Pentatune"; Filename: "{app}\pentatune.exe"
Name: "{autodesktop}\Pentatune"; Filename: "{app}\pentatune.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\pentatune.exe"; Description: "Start Pentatune"; Flags: nowait postinstall skipifsilent
