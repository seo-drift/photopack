# Сборка PhotoPack: портативная папка + zip. Запуск из корня проекта:
#   powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# Если установлен Inno Setup 6 — дополнительно соберётся установщик PhotoPack_Setup_<версия>.exe
# Ошибки проверяем по $LASTEXITCODE: PyInstaller пишет обычный ход сборки в stderr,
# и режим "Stop" в Windows PowerShell 5.1 принял бы его за ошибку.
$ErrorActionPreference = "Continue"
$root = Split-Path $PSScriptRoot -Parent
Set-Location $root

$version = (Select-String -Path photopack\__init__.py -Pattern '"([\d.]+)"').Matches[0].Groups[1].Value
Write-Host "PhotoPack $version"

python packaging\make_icon.py | Out-Null
python -m PyInstaller packaging\PhotoPack.spec --noconfirm --clean --distpath dist --workpath build
if ($LASTEXITCODE -ne 0) { throw "PyInstaller завершился с ошибкой" }

# быстрая проверка собранного: версия и профили из консольной версии
& dist\PhotoPack\photopack-cli.exe --version
if ($LASTEXITCODE -ne 0) { throw "photopack-cli.exe не запускается" }

# портативный zip
$zip = "dist\PhotoPack_${version}_portable.zip"
if (Test-Path $zip) { Remove-Item $zip }
Compress-Archive -Path dist\PhotoPack -DestinationPath $zip -CompressionLevel Optimal -ErrorAction Stop
Write-Host "Портативная версия: $zip"

# установщик (необязательно)
$iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
          "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
if ($iscc) {
    & $iscc "/DAppVersion=$version" packaging\PhotoPack.iss
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup завершился с ошибкой" }
} else {
    Write-Host "Inno Setup 6 не найден — установщик не собран (портативной версии и встроенной установки достаточно)."
}
