; Inno Setup-skript för Windows-installeraren. Bygg efter PyInstaller, från repots rot:
;   iscc /DAppVersion=0.1.0 packaging\windows\research-tui.iss
; Resultat: dist\ResearchTUI-Setup-<version>.exe
;
; Installerar per användare (ingen administratör behövs) och kan kopiera in en
; inställningsfil som användaren har fått. Tyst installation med inställningsfil:
;   ResearchTUI-Setup-0.1.0.exe /SILENT /CONFIG="C:\sökväg\config.toml"

#ifndef AppVersion
  #define AppVersion "0.0.0"
#endif
#define AppName "Chalmers Research TUI"
#define AppExe "research-tui.exe"

[Setup]
AppId={{13FA3054-2458-4D72-AD3C-B26526C63404}
AppName={#AppName}
AppVersion={#AppVersion}
AppPublisher=Chalmers bibliotek
AppPublisherURL=https://github.com/ChalmersLibrary/chalmers-research-tui
DefaultDirName={localappdata}\Programs\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=yes
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=..\..\dist
OutputBaseFilename=ResearchTUI-Setup-{#AppVersion}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
UninstallDisplayIcon={app}\{#AppExe}
UninstallDisplayName={#AppName}

[Languages]
; Svenska finns bland de officiella översättningarna i nyare Inno Setup; annars engelska.
#if FileExists(AddBackslash(CompilerPath) + "Languages\Swedish.isl")
Name: "sv"; MessagesFile: "compiler:Languages\Swedish.isl"
#else
Name: "en"; MessagesFile: "compiler:Default.isl"
#endif

[Tasks]
Name: "desktopicon"; Description: "Skapa en genväg på skrivbordet"; Flags: unchecked

[Files]
Source: "..\..\dist\research-tui\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[InstallDelete]
; Gamla bibliotek från en tidigare version ska inte ligga kvar bredvid de nya.
Type: filesandordirs; Name: "{app}\_internal"

[Icons]
Name: "{autoprograms}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{userdocs}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{userdocs}"; Tasks: desktopicon

[Run]
; shellexec: starta i användarens standardterminal (Windows Terminal på Windows 11).
Filename: "{app}\{#AppExe}"; WorkingDir: "{userdocs}"; Description: "Starta {#AppName}"; Flags: postinstall nowait skipifsilent shellexec

[Code]
var
  ConfigPage: TInputFileWizardPage;

function ConfigTarget: String;
begin
  Result := ExpandConstant('{userappdata}\chalmers-research-tui\config.toml');
end;

procedure InitializeWizard;
var
  Note: String;
begin
  if FileExists(ConfigTarget) then
    Note := 'Det finns redan en inställningsfil. Väljer du en ny ersätts den; lämnar du fältet tomt behålls den.'
  else
    Note := 'Lämna fältet tomt om du vill lägga dit filen senare.';
  ConfigPage := CreateInputFilePage(wpSelectTasks,
    'Inställningsfil',
    'Välj inställningsfilen (config.toml) som du har fått.',
    'Filen innehåller serveradresser och inloggning. Den kopieras till' + #13#10 +
    ConfigTarget + #13#10#13#10 + Note);
  ConfigPage.Add('Inställningsfil:', 'Inställningsfiler (*.toml)|*.toml|Alla filer|*.*', '.toml');
  ConfigPage.Values[0] := ExpandConstant('{param:CONFIG|}');
end;

function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;
  if (CurPageID = ConfigPage.ID) and (Trim(ConfigPage.Values[0]) <> '')
     and not FileExists(Trim(ConfigPage.Values[0])) then
  begin
    MsgBox('Filen finns inte:' + #13#10 + ConfigPage.Values[0], mbError, MB_OK);
    Result := False;
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Source: String;
  Content: AnsiString;
begin
  if CurStep <> ssPostInstall then
    Exit;
  Source := Trim(ConfigPage.Values[0]);
  if Source = '' then
    Exit;
  { Byte för byte: filen är UTF-8 och ska inte konverteras. }
  if not LoadStringFromFile(Source, Content) then
  begin
    MsgBox('Kunde inte läsa inställningsfilen:' + #13#10 + Source, mbError, MB_OK);
    Exit;
  end;
  ForceDirectories(ExtractFileDir(ConfigTarget));
  if not SaveStringToFile(ConfigTarget, Content, False) then
    MsgBox('Kunde inte spara inställningsfilen till:' + #13#10 + ConfigTarget, mbError, MB_OK);
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if (CurUninstallStep = usPostUninstall) and FileExists(ConfigTarget) and not UninstallSilent then
    if MsgBox('Ta även bort inställningsfilen med serveradresser och inloggning?' + #13#10 + ConfigTarget,
              mbConfirmation, MB_YESNO) = IDYES then
    begin
      DeleteFile(ConfigTarget);
      RemoveDir(ExtractFileDir(ConfigTarget));
    end;
end;
