; Inno Setup script for Screen Translate (PyInstaller --onedir bundle)
#ifndef AppVersion
  #define AppVersion "3.4.0"
#endif

[Setup]
AppId={{8F8B4C2A-3C7E-4D62-9D1A-2B9E7C4E6F01}
AppName=Screen Translate
AppVersion={#AppVersion}
AppPublisher=Dadangdut33
AppPublisherURL=https://github.com/Dadangdut33/Screen-Translate
AppSupportURL=https://github.com/Dadangdut33/Screen-Translate/issues
DefaultDirName={autopf}\Screen Translate
DefaultGroupName=Screen Translate
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
PrivilegesRequiredOverridesAllowed=dialog
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\release
OutputBaseFilename=screen-translate-Windows-X64-Setup
SetupIconFile=..\..\screen_translate\assets\logo.ico
UninstallDisplayIcon={app}\screen-translate.exe
Compression=lzma2
SolidCompression=yes
WizardStyle=modern

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked
Name: "startup"; Description: "Run Screen Translate in the background at Windows startup"; GroupDescription: "Startup:"; Flags: unchecked

[InstallDelete]
Type: filesandordirs; Name: "{app}\_internal\screen_translate-*.dist-info"

[Files]
Source: "..\..\dist\screen-translate\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{autoprograms}\Screen Translate"; Filename: "{app}\screen-translate.exe"
Name: "{autodesktop}\Screen Translate"; Filename: "{app}\screen-translate.exe"; Tasks: desktopicon

[Registry]
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; ValueName: "ScreenTranslate"; ValueData: """{app}\screen-translate.exe"" -s"; Flags: uninsdeletevalue; Tasks: startup

[Run]
Filename: "{app}\screen-translate.exe"; WorkingDir: "{app}"; Description: "{cm:LaunchProgram,Screen Translate}"; Flags: nowait postinstall skipifsilent shellexec runasoriginaluser
