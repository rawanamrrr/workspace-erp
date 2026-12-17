; Inno Setup script — builds a one-click Windows installer for the DigiSpace desktop app.
; Compile with:  ISCC.exe installer.iss   (output: installer_output\DigiSpace-Setup.exe)
; Prerequisite:  build dist\DigiSpace first  (see docs/BUILD_EXE.md)

#define AppName "DigiSpace"
; The version comes from textile_pos/version.py via scripts/build_release.ps1 (/DAppVer=...).
#ifndef AppVer
  #define AppVer "1.0.0"
#endif
#define AppPublisher "DigiSpace"
#define AppExe "DigiSpace.exe"
#define AppPort "8086"

; The two big third-party installers are optional at build time: with them in vendor\ the
; setup is complete offline (~550 MB); without them it is a small one that fits any flash
; drive, offers no PostgreSQL install and explains where to get WebView2 if it is missing.
#define PgSetup "vendor\postgresql-setup.exe"
#define WebView2Setup "vendor\MicrosoftEdgeWebView2RuntimeInstallerX64.exe"
#if FileExists(AddBackslash(SourcePath) + PgSetup)
  #define BundlePg
#endif
#if FileExists(AddBackslash(SourcePath) + WebView2Setup)
  #define BundleWebView2
#endif

[Setup]
AppId={{CEDF7DFD-513B-433C-BDBD-51A6087FB679}
AppName={#AppName}
AppVersion={#AppVer}
AppPublisher={#AppPublisher}
DefaultDirName={autopf}\DigiSpace
DefaultGroupName=DigiSpace
DisableProgramGroupPage=yes
; DigiSpace (workspaces) is a separate product from DigiFlow (cafes): its own AppId, folder,
; data and port, so the two live side by side and neither installer can replace the other.
; Never put the DigiFlow AppId back here.
UsePreviousAppDir=yes
UsePreviousGroup=yes
OutputDir=installer_output
OutputBaseFilename=DigiSpace-Setup-{#AppVer}
SetupIconFile=app_icon.ico
WizardImageFile=installer_assets\wizard-1x.bmp,installer_assets\wizard-2x.bmp
WizardSmallImageFile=installer_assets\wizard-small-55.bmp,installer_assets\wizard-small-110.bmp
UninstallDisplayIcon={app}\{#AppExe}
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
; A POS terminal is per-machine software:
PrivilegesRequired=admin

[Languages]
Name: "arabic"; MessagesFile: "compiler:Languages\Arabic.isl"
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"; Flags: checkedonce
; The PC this is installed on holds the data and serves the other devices, so it has to be
; running, reachable and awake during working hours. All three can be unticked.
Name: "autostart"; Description: "تشغيل البرنامج تلقائياً مع بدء ويندوز / Start with Windows"; GroupDescription: "جهاز الاستقبال (السيرفر) / Reception PC (server):"; Flags: checkedonce
Name: "lan"; Description: "السماح لباقي أجهزة الاستقبال بفتح النظام من المتصفح / Let other reception devices open it"; GroupDescription: "جهاز الاستقبال (السيرفر) / Reception PC (server):"; Flags: checkedonce
Name: "awake"; Description: "عدم دخول الجهاز في وضع السكون وهو متصل بالكهرباء / Never sleep while plugged in"; GroupDescription: "جهاز الاستقبال (السيرفر) / Reception PC (server):"; Flags: checkedonce

[Files]
; Ship the entire PyInstaller onedir output — but NEVER the runtime data\ folder
; (that's the customer's own database/media, created fresh on first launch).
Source: "dist\DigiSpace\*"; DestDir: "{app}"; Excludes: "data\*,data,*.log"; Flags: recursesubdirs createallsubdirs ignoreversion
; PostgreSQL server installer — extracted to a temp folder, run silently, then deleted
; (deleteafterinstall), so ~350 MB never lingers in Program Files. Only extracted at all
; when the customer actually opted into installing it (Check), so a SQLite install pays
; no time cost for it.
#ifdef BundlePg
Source: "{#PgSetup}"; DestDir: "{tmp}"; DestName: "postgresql-setup.exe"; Flags: deleteafterinstall; Check: ShouldInstallPostgres
#endif
; Microsoft Edge WebView2 runtime — the engine the app's whole UI renders in. Windows 11
; ships it; Windows 10 generally does NOT, and without it pywebview silently falls back to
; the old Internet Explorer engine, which cannot run the app's JavaScript at all: the
; customer gets a window of raw, unstyled HTML and no explanation. The full offline
; installer is bundled (rather than the ~2 MB bootstrapper) so a till with no internet
; still ends up with a working program. Extracted only when it's actually missing.
#ifdef BundleWebView2
Source: "{#WebView2Setup}"; DestDir: "{tmp}"; Flags: deleteafterinstall; Check: ShouldInstallWebView2
#endif

[Dirs]
; The app writes its database/media here; keep it on uninstall (don't delete customer data).
Name: "{app}\data"; Permissions: users-modify

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"
Name: "{group}\Uninstall {#AppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: desktopicon
Name: "{commonstartup}\{#AppName}"; Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Tasks: autostart

[InstallDelete]
; Unticking "start with Windows" on a later run takes the shortcut away again.
Type: files; Name: "{commonstartup}\{#AppName}.lnk"; Tasks: not autostart

[Run]
; Other devices may open the system only on a network marked Private, and only from that same
; network, so a laptop that joins the visitors' (Public) Wi-Fi by mistake shows them nothing.
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#AppName}"""; Flags: runhidden
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall add rule name=""{#AppName}"" dir=in action=allow protocol=TCP localport={#AppPort} program=""{app}\{#AppExe}"" remoteip=localsubnet profile=private,domain"; Flags: runhidden; Tasks: lan
; Awake and working with the lid closed, as long as the charger is in. On battery nothing changes.
; (The lid setting is named by its ids: the short name LIDACTION is missing on some Windows 11 PCs.)
Filename: "{sys}\powercfg.exe"; Parameters: "/change standby-timeout-ac 0"; Flags: runhidden; Tasks: awake
Filename: "{sys}\powercfg.exe"; Parameters: "/change hibernate-timeout-ac 0"; Flags: runhidden; Tasks: awake
Filename: "{sys}\powercfg.exe"; Parameters: "/setacvalueindex SCHEME_CURRENT 4f971e89-eebd-4455-a8de-9e59040e7347 5ca83367-6e45-459f-a27b-476b1d01c936 0"; Flags: runhidden; Tasks: awake
Filename: "{sys}\powercfg.exe"; Parameters: "/setactive SCHEME_CURRENT"; Flags: runhidden; Tasks: awake
#ifdef BundlePg
; Silent PostgreSQL server install. --superpassword must match what goes into
; db_config.json, or the app won't be able to log in afterwards. stackbuilder is
; disabled: it's an interactive add-on downloader with no place in an unattended install.
Filename: "{tmp}\postgresql-setup.exe"; \
  Parameters: "--mode unattended --unattendedmodeui minimal --disable-components stackbuilder --superpassword ""{code:GetPgPassword}"" --serverport {code:GetPgPort}"; \
  StatusMsg: "جارٍ تثبيت PostgreSQL (قد يستغرق عدة دقائق)... / Installing PostgreSQL..."; \
  Check: ShouldInstallPostgres; Flags: waituntilterminated
#endif
#ifdef BundleWebView2
; Must finish BEFORE the app can be launched below — starting DigiSpace without this
; present is exactly the broken-looking window this bundle exists to prevent.
Filename: "{tmp}\MicrosoftEdgeWebView2RuntimeInstallerX64.exe";   Parameters: "/silent /install";   StatusMsg: "جارٍ تثبيت مكوّن Microsoft Edge WebView2... / Installing Microsoft Edge WebView2...";   Check: ShouldInstallWebView2; Flags: waituntilterminated
#endif
Filename: "{app}\{#AppExe}"; Description: "{cm:LaunchProgram,{#AppName}}"; Flags: nowait postinstall skipifsilent
; An in-app update (/UPDATE=1, always silent): open the program again when done.
Filename: "{app}\{#AppExe}"; WorkingDir: "{app}"; Flags: nowait runasoriginaluser; Check: IsInAppUpdate

[UninstallRun]
Filename: "{sys}\netsh.exe"; Parameters: "advfirewall firewall delete rule name=""{#AppName}"""; Flags: runhidden; RunOnceId: "firewall"

[UninstallDelete]
; Remove only the program; the customer's data\ folder is intentionally preserved.
Type: filesandordirs; Name: "{app}\_internal"
; The DB connection file is generated by this installer, so it goes with the program.
; (It holds no customer data — just where to find the database.)
Type: files; Name: "{app}\db_config.json"

[Code]
{ Started by the program's own updater (licensing/updater.py passes /UPDATE=1). }
function IsInAppUpdate(): Boolean;
begin
  Result := ExpandConstant('{param:UPDATE|0}') = '1';
end;

{ ── Optional PostgreSQL setup ──────────────────────────────────────────────────
  The app ships on SQLite, which needs zero setup and is fine for a single-PC shop.
  A branch running several tills/phones against one server is better on PostgreSQL,
  so offer it here and write the connection details to db_config.json, which
  pos_launcher.py reads at startup (see _load_db_config there).
  Leaving the checkbox unticked keeps the SQLite default. }

var
  PgPage: TInputQueryWizardPage;
  PgOptPage: TInputOptionWizardPage;

{ The "install the PostgreSQL software" choice, which exists only when it is bundled. }
function PgInstallChosen(): Boolean;
begin
#ifdef BundlePg
  Result := PgOptPage.Values[1];
#else
  Result := False;
#endif
end;

{ Is a PostgreSQL server already on this machine? Used to decide whether to offer
  installing the bundled one — installing a second server over an existing one would
  collide on the port and confuse the customer. }
function IsPostgresPresent(): Boolean;
begin
  Result := DirExists(ExpandConstant('{commonpf}\PostgreSQL')) or
            DirExists(ExpandConstant('{commonpf32}\PostgreSQL'));
end;

procedure InitializeWizard();
begin
  PgOptPage := CreateInputOptionPage(wpSelectTasks,
    'قاعدة البيانات / Database',
    'اختر طريقة تخزين البيانات',
    'اتركهما فارغين لاستخدام قاعدة البيانات الداخلية (SQLite) — لا تحتاج أي إعداد، ومناسبة لجهاز واحد.' + #13#10#13#10 +
    'الخيار الأول: البرنامج يخزّن بياناته في PostgreSQL بدل SQLite (لو الفرع فيه أكثر من جهاز/كاشير على نفس البيانات).' + #13#10 +
    'الخيار الثاني: يثبّت برنامج PostgreSQL نفسه على هذا الجهاز — اختره فقط لو PostgreSQL غير مثبّت هنا.' + #13#10 +
    'الخيار الثاني لا يعمل إلا مع الأول.' + #13#10#13#10 +
    'Leave both unticked to use the built-in SQLite database (no setup). The first ' +
    'option makes the app STORE its data in PostgreSQL; the second INSTALLS the ' +
    'PostgreSQL software itself. The second only applies together with the first.',
    False, False);
  PgOptPage.Add('١) خزّن البيانات في PostgreSQL بدل SQLite / Store data in PostgreSQL');
#ifdef BundlePg
  if IsPostgresPresent() then
    PgOptPage.Add('٢) ثبّت برنامج PostgreSQL على هذا الجهاز — (تم العثور على نسخة مثبّتة بالفعل) / Install PostgreSQL software (already found on this PC)')
  else
    PgOptPage.Add('٢) ثبّت برنامج PostgreSQL على هذا الجهاز — (غير مثبّت، مطلوب) / Install PostgreSQL software (not found — required)');
  { Pre-tick installing the server only when none was found — if one is already here,
    installing another would fight over the port. }
  PgOptPage.Values[1] := not IsPostgresPresent();
#endif
  PgOptPage.Values[0] := False;

  PgPage := CreateInputQueryPage(PgOptPage.ID,
    'إعدادات PostgreSQL', 'بيانات الاتصال بقاعدة البيانات',
    'لو اخترت تثبيت الخادم، ستُستخدم كلمة المرور هذه لحساب postgres.' + #13#10 +
    'وسيتم إنشاء قاعدة البيانات تلقائياً عند أول تشغيل لو لم تكن موجودة.' + #13#10 +
    'If installing the server, this password is set for the postgres account. The ' +
    'database itself is created automatically on first launch.');
  PgPage.Add('اسم قاعدة البيانات / Database name:', False);
  PgPage.Add('المستخدم / User:', False);
  PgPage.Add('كلمة المرور / Password:', True);
  PgPage.Add('الخادم / Host:', False);
  PgPage.Add('المنفذ / Port:', False);
  PgPage.Values[0] := 'digispace';
  PgPage.Values[1] := 'postgres';
  PgPage.Values[3] := '127.0.0.1';
  PgPage.Values[4] := '5432';
end;

{ Skip the connection page entirely unless PostgreSQL was chosen, and the question itself
  when there is no PostgreSQL here and none in this setup: there is only one answer then. }
function ShouldSkipPage(PageID: Integer): Boolean;
begin
  Result := (PageID = PgPage.ID) and (not PgOptPage.Values[0]);
#ifndef BundlePg
  if (PageID = PgOptPage.ID) and (not IsPostgresPresent()) then Result := True;
#endif
end;

// Is a USABLE WebView2 runtime already on this machine?
//
// 'Usable' means what pywebview means by it (webview/platforms/winforms.py::_is_chromium):
// build 86.0.622.0 or newer, in any of the four channels it accepts. Merely checking that
// SOME version key exists is not enough -- a machine carrying an OLD WebView2 would be
// skipped by this installer, and then the app itself would refuse to start because that
// build is below pywebview's floor. The customer would be left with an error the
// installer could have fixed. So the version is compared here, exactly as the app does.
//
// Note: // comments, not braces -- a Pascal { } comment does not nest, so a { } pair
// mentioned inside one would close it early and break the compile.
// Backslashes are built with Chr(92) rather than typed literally, which keeps the
// registry paths readable and immune to escaping mistakes.
function WebView2BuildUsable(const Version: string): Boolean;
var
  Have, Need: Int64;
begin
  Result := False;
  if Version = '' then Exit;
  if not StrToVersion(Version, Have) then Exit;
  if not StrToVersion('86.0.622.0', Need) then Exit;
  Result := ComparePackedVersion(Have, Need) >= 0;
end;

function IsWebView2Present(): Boolean;
var
  Version, KeyPath, BS: string;
  Guids: array[0..3] of string;
  i: Integer;
begin
  Result := False;
  BS := Chr(92);
  Guids[0] := '{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}';  // stable runtime (what this installer ships)
  Guids[1] := '{2CD8A007-E189-409D-A2C8-9AF4EF3C72AA}';  // beta
  Guids[2] := '{0D50BFEC-CD6A-4F9A-964C-C7416E3ACB10}';  // dev
  Guids[3] := '{65C35B14-6C1D-4122-AC46-7148CC9D6497}';  // canary
  for i := 0 to 3 do
  begin
    KeyPath := 'Microsoft' + BS + 'EdgeUpdate' + BS + 'Clients' + BS + Guids[i];
    if RegQueryStringValue(HKLM, 'SOFTWARE' + BS + 'WOW6432Node' + BS + KeyPath, 'pv', Version) then
      if WebView2BuildUsable(Version) then begin Result := True; Exit; end;
    if RegQueryStringValue(HKLM, 'SOFTWARE' + BS + KeyPath, 'pv', Version) then
      if WebView2BuildUsable(Version) then begin Result := True; Exit; end;
    if RegQueryStringValue(HKCU, 'SOFTWARE' + BS + KeyPath, 'pv', Version) then
      if WebView2BuildUsable(Version) then begin Result := True; Exit; end;
  end;
end;

{ Install the bundled runtime when it is missing OR too old to be usable. The Evergreen
  installer upgrades an existing runtime in place, so this repairs an outdated machine
  instead of leaving the app to fail on it. A machine that already has a usable build is
  skipped, so nothing is reinstalled needlessly. }
function ShouldInstallWebView2(): Boolean;
begin
  Result := not IsWebView2Present();
end;

{ Only install the bundled server when PostgreSQL was chosen AND the customer asked for
  it. Referenced by both [Files] and [Run]. }
function ShouldInstallPostgres(): Boolean;
begin
  Result := PgOptPage.Values[0] and PgInstallChosen();
end;

function GetPgPassword(Param: string): string;
begin
  Result := PgPage.Values[2];
end;

function GetPgPort(Param: string): string;
begin
  Result := PgPage.Values[4];
end;

{ A blank password would make the silent server install produce an account the app then
  can't log into — catch it on the page itself rather than failing much later. }
function NextButtonClick(CurPageID: Integer): Boolean;
begin
  Result := True;

  { Choosing "store data in PostgreSQL" on a PC that has no PostgreSQL, without also
    ticking "install it", produces an app that cannot start — catch that here instead of
    letting them discover it after the install finishes. }
  if (CurPageID = PgOptPage.ID) and PgOptPage.Values[0] and (not PgInstallChosen())
     and (not IsPostgresPresent()) then
  begin
    if MsgBox('لم يتم العثور على PostgreSQL على هذا الجهاز، ولم تختر تثبيته.' + #13#10 +
              'البرنامج لن يستطيع العمل بدونه.' + #13#10#13#10 +
              'هل تريد المتابعة على أي حال؟' + #13#10#13#10 +
              'PostgreSQL was not found and you chose not to install it — the app will ' +
              'not be able to start. Continue anyway?',
              mbConfirmation, MB_YESNO) = IDNO then
      Result := False;
    Exit;
  end;

  if (CurPageID = PgPage.ID) then
  begin
    if Trim(PgPage.Values[2]) = '' then
    begin
      MsgBox('من فضلك أدخل كلمة مرور لقاعدة البيانات.' + #13#10 +
             'Please enter a database password.', mbError, MB_OK);
      Result := False;
    end
    else if Trim(PgPage.Values[0]) = '' then
    begin
      MsgBox('من فضلك أدخل اسم قاعدة البيانات.' + #13#10 +
             'Please enter a database name.', mbError, MB_OK);
      Result := False;
    end;
  end;
end;

function JsonEscape(const S: string): string;
begin
  Result := S;
  StringChangeEx(Result, '\', '\\', True);
  StringChangeEx(Result, '"', '\"', True);
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Json: string;
  ErrorCode: Integer;
begin
#ifndef BundleWebView2
  { A small setup carries no WebView2. Windows 11 and an updated Windows 10 have it; on any
    other PC the program could not open, so say so now and offer Microsoft's own installer. }
  if (CurStep = ssPostInstall) and (not IsWebView2Present()) then
    if SuppressibleMsgBox('ينقص هذا الجهاز مكوّن Microsoft Edge WebView2، ولن يفتح البرنامج بدونه.' + #13#10 +
         'وصّل الجهاز بالإنترنت واضغط «موافق» لتنزيله من موقع مايكروسوفت، ثم شغّل الملف الذي ينزل.' + #13#10#13#10 +
         'This PC has no Microsoft Edge WebView2 and the program cannot open without it. Connect to ' +
         'the internet and press OK to get it from Microsoft, then run the downloaded file.',
         mbInformation, MB_OKCANCEL, IDCANCEL) = IDOK then
      ShellExec('open', 'https://go.microsoft.com/fwlink/p/?LinkId=2124703', '', '', SW_SHOWNORMAL, ewNoWait, ErrorCode);
#endif

  { ssDone runs after the [Run] entries, so this is where we can tell whether the
    bundled PostgreSQL install actually succeeded. Without this check a failed silent
    install would go unnoticed until the app refused to start later with a connection
    error, and nobody would connect that back to the installer. }
  if CurStep = ssDone then
  begin
    if ShouldInstallPostgres() and (not IsPostgresPresent()) then
      MsgBox('لم يكتمل تثبيت PostgreSQL.' + #13#10#13#10 +
             'ثبّت PostgreSQL يدوياً ثم شغّل البرنامج مرة أخرى، أو أعد التثبيت واختر ' +
             'قاعدة البيانات الداخلية (SQLite).' + #13#10#13#10 +
             'PostgreSQL was not installed. Install it manually and start the app again, ' +
             'or re-run this installer and choose the built-in SQLite database.',
             mbError, MB_OK);
    Exit;
  end;

  if CurStep <> ssPostInstall then
    Exit;

  { An in-app update never touches the database settings (the wizard pages were skipped). }
  if IsInAppUpdate() then
    Exit;

  if PgOptPage.Values[0] then
  begin
    Json :=
      '{' + #13#10 +
      '  "engine": "postgres",' + #13#10 +
      '  "name": "'     + JsonEscape(PgPage.Values[0]) + '",' + #13#10 +
      '  "user": "'     + JsonEscape(PgPage.Values[1]) + '",' + #13#10 +
      '  "password": "' + JsonEscape(PgPage.Values[2]) + '",' + #13#10 +
      '  "host": "'     + JsonEscape(PgPage.Values[3]) + '",' + #13#10 +
      '  "port": "'     + JsonEscape(PgPage.Values[4]) + '"' + #13#10 +
      '}' + #13#10;
    SaveStringToFile(ExpandConstant('{app}\db_config.json'), Json, False);
  end
  else if FileExists(ExpandConstant('{app}\db_config.json')) then
  begin
    { An update must not quietly move a PostgreSQL customer onto an empty SQLite file (it
      looks like all their data vanished). Keep the connection unless they say otherwise;
      a silent install always keeps it. }
    if SuppressibleMsgBox('البرنامج متصل حالياً بقاعدة بيانات PostgreSQL.' + #13#10 +
         'هل تريد إلغاء هذا الاتصال والبدء بقاعدة بيانات داخلية (SQLite)؟ لن تظهر بياناتك الحالية.' + #13#10#13#10 +
         'The app is connected to PostgreSQL. Disconnect and use the built-in SQLite database instead?',
         mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES then
      DeleteFile(ExpandConstant('{app}\db_config.json'));
  end;
end;
