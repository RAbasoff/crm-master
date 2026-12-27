; ProMaster — установка на сервер компании
; Сборка: ISCC.exe server_setup.iss  (из папки СЕРВЕР)

#define MyAppName "ProMaster Server"
#define MyAppVersion "2.20.14.01"
#define MyAppPublisher "A.B.A.S.O.F.F."
#define SrcDir "CRM_Server"

[Setup]
AppId={{B7E4C1A2-9F3D-4E8B-A1C2-PROMASTER212}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\ProMasterServer
DefaultGroupName=ProMaster
DisableProgramGroupPage=yes
OutputDir=.
OutputBaseFilename=ProMaster_Server_Setup_{#MyAppVersion}
SetupIconFile=..\static\crm.ico
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
UninstallDisplayIcon={app}\app.py

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"
Name: "dutch"; MessagesFile: "compiler:Languages\Dutch.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Files]
Source: "{#SrcDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Dirs]
Name: "{app}\instance"
Name: "{app}\static\uploads"
Name: "{app}\backups"

[Icons]
Name: "{group}\Инструкция по установке"; Filename: "{app}\README_SERVER.txt"
Name: "{group}\Удалить ProMaster Server"; Filename: "{uninstallexe}"

[Icons]
Name: "{group}\Запустить ProMaster Server"; Filename: "python.exe"; Parameters: "run_server.py"; WorkingDir: "{app}"; IconFilename: "{app}\static\crm.ico"
; Автозапуск вместе с Windows — сервер поднимается сам после перезагрузки
Name: "{commonstartup}\ProMaster Server"; Filename: "python.exe"; Parameters: "run_server.py"; WorkingDir: "{app}"; IconFilename: "{app}\static\crm.ico"

[Run]
; Открыть порт 8080 в брандмауэре Windows — иначе другие компьютеры не подключатся
Filename: "netsh.exe"; Parameters: "advfirewall firewall add rule name=""ProMaster Server 8080"" dir=in action=allow protocol=TCP localport=8080"; Flags: runhidden waituntilterminated
Filename: "python.exe"; Parameters: "run_server.py"; WorkingDir: "{app}"; Description: "Запустить ProMaster Server"; Flags: nowait postinstall skipifsilent
Filename: "notepad.exe"; Parameters: """{app}\README_SERVER.txt"""; Description: "Открыть инструкцию"; Flags: postinstall nowait shellexec skipifsilent

[Code]
function InitializeSetup(): Boolean;
begin
  Result := True;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  DbPath, BakDir, BakPath, Cmd: String;
  ResCode: Integer;
begin
  Result := '';
  DbPath := ExpandConstant('{app}\instance\werkplaats.db');
  BakDir := ExpandConstant('{app}\backups');
  if FileExists(DbPath) then
  begin
    ForceDirectories(BakDir);
    BakPath := BakDir + '\werkplaats_before_update_' + GetDateTimeString('yyyymmdd_hhnn', #0, #0) + '.db';
    CopyFile(DbPath, BakPath, True);
  end;
  // Остановить только запущенный run_server.py перед обновлением файлов
  Cmd := '-NoProfile -WindowStyle Hidden -Command "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match ''run_server\.py'' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"';
  Exec('powershell.exe', Cmd, '', SW_HIDE, ewWaitUntilTerminated, ResCode);
end;

// Данные (instance, uploads, backups) при удалении НЕ трогаем
[UninstallDelete]
Type: files; Name: "{app}\*.log"
Type: filesandordirs; Name: "{app}\__pycache__"
