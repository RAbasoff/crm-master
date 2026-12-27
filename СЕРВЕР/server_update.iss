; ProMaster — быстрое обновление уже установленного сервера компании (без потери данных)
; Сборка: ISCC.exe server_update.iss  (из папки СЕРВЕР)

#define MyAppName "ProMaster Server — Update"
#define MyAppVersion "2.20.14.02"
#define MyAppPublisher "A.B.A.S.O.F.F."
#define SrcDir "CRM_Server"

[Setup]
AppId={{B7E4C1A2-9F3D-4E8B-A1C2-PROMASTER212}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\ProMasterServer
DisableDirPage=auto
DefaultGroupName=ProMaster
DisableProgramGroupPage=yes
OutputDir=.
OutputBaseFilename=ProMaster_Server_Update_{#MyAppVersion}
SetupIconFile=..\static\crm.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
Uninstallable=no

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "dutch"; MessagesFile: "compiler:Languages\Dutch.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Messages]
russian.WelcomeLabel2=Эта программа обновит установленный сервер ProMaster CRM на актуальную версию {#MyAppVersion}.%n%nПеред обновлением будет автоматически создана резервная копия базы данных в папке backups. База данных (instance), фото (static\uploads) и резервные копии (backups) НЕ удаляются.%n%nНажмите «Далее», чтобы продолжить.
dutch.WelcomeLabel2=Dit programma werkt de geïnstalleerde ProMaster CRM-server bij naar versie {#MyAppVersion}.%n%nVóór de update wordt automatisch een back-up van de database gemaakt in de map backups. De database (instance), foto's (static\uploads) en back-ups (backups) blijven volledig behouden.%n%nKlik op «Volgende» om door te gaan.
english.WelcomeLabel2=This program updates the installed ProMaster CRM server to version {#MyAppVersion}.%n%nBefore updating, a backup of the database will be saved automatically to the backups folder. Database (instance), photos (static\uploads) and backups are never deleted.%n%nClick Next to continue.

[Files]
; Обновляется ТОЛЬКО код программы — instance, static\uploads, backups и .env не трогаются
Source: "{#SrcDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Dirs]
Name: "{app}\instance"
Name: "{app}\static\uploads"
Name: "{app}\backups"

[Run]
Filename: "python.exe"; Parameters: "run_server.py"; WorkingDir: "{app}"; Description: "Запустить ProMaster Server ({#MyAppVersion})"; Flags: nowait postinstall skipifsilent

[Code]
function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  DbPath, BakDir, BakPath, Cmd: String;
  ResCode: Integer;
begin
  Result := '';
  DbPath := ExpandConstant('{app}\instance\werkplaats.db');
  BakDir := ExpandConstant('{app}\backups');
  ForceDirectories(ExpandConstant('{app}\instance'));
  ForceDirectories(ExpandConstant('{app}\static\uploads'));
  ForceDirectories(BakDir);
  if FileExists(DbPath) then
  begin
    BakPath := BakDir + '\werkplaats_before_update_{#MyAppVersion}_' + GetDateTimeString('yyyymmdd_hhnn', #0, #0) + '.db';
    if not CopyFile(DbPath, BakPath, True) then
    begin
      Result := 'Не удалось создать резервную копию базы данных перед обновлением! Обновление остановлено.';
      Exit;
    end;
  end;
  // Остановить только запущенный run_server.py, чтобы файлы не были заблокированы
  Cmd := '-NoProfile -WindowStyle Hidden -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match ''run_server\.py'' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"';
  Exec('powershell.exe', Cmd, '', SW_HIDE, ewWaitUntilTerminated, ResCode);
end;
