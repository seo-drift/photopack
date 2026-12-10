; Установщик PhotoPack (Inno Setup 6). Собирается из packaging\build.ps1, если Inno Setup установлен:
;   ISCC.exe /DAppVersion=1.0.0 packaging\PhotoPack.iss
; Установка «для текущего пользователя»: без прав администратора, как и встроенная установка из меню «?».

#ifndef AppVersion
  #define AppVersion "1.0.0"
#endif

[Setup]
AppId={{6E0F6C1B-5B7A-4C1E-9C55-2B1F3B8D7A10}
AppName=PhotoPack
AppVersion={#AppVersion}
AppVerName=PhotoPack {#AppVersion}
AppPublisher=SEO Drift
AppPublisherURL=https://seo-drift.ru/
AppSupportURL=https://github.com/seo-drift/photopack/issues
AppUpdatesURL=https://github.com/seo-drift/photopack/releases/latest
AppCopyright=Автор: Роман Михальчук (SEO Drift)
DefaultDirName={localappdata}\Programs\PhotoPack
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
; пути от корня проекта, без «..»: иначе длинные пути Qt упираются в лимит Windows 260 символов
SourceDir=..
OutputDir=dist
OutputBaseFilename=PhotoPack_Setup_{#AppVersion}
SetupIconFile=photopack\icon.ico
UninstallDisplayIcon={app}\PhotoPack.exe
Compression=lzma2/max
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
CloseApplications=yes

[Languages]
Name: "ru"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
Name: "desktop"; Description: "Ярлык на рабочем столе"; GroupDescription: "Дополнительно:"
Name: "sendto"; Description: "Пункт «Отправить → PhotoPack» в меню Проводника"; GroupDescription: "Дополнительно:"

[Files]
Source: "dist\PhotoPack\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{userprograms}\PhotoPack"; Filename: "{app}\PhotoPack.exe"; Comment: "Фото товаров для сайта: размеры, форматы, вес"
Name: "{userdesktop}\PhotoPack"; Filename: "{app}\PhotoPack.exe"; Tasks: desktop
Name: "{usersendto}\PhotoPack"; Filename: "{app}\PhotoPack.exe"; Comment: "Обработать фото в PhotoPack"; Tasks: sendto

[Run]
Filename: "{app}\PhotoPack.exe"; Description: "Запустить PhotoPack"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
Type: filesandordirs; Name: "{app}"
