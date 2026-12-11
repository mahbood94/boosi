$ErrorActionPreference = 'Stop'
$RequiredGradle = '8.14.4'
Push-Location $PSScriptRoot
try {
    if (-not (Get-Command gradle -ErrorAction SilentlyContinue)) {
        throw "Gradle $RequiredGradle is required. Install Android Studio/Gradle or use the included GitHub Actions workflow."
    }
    $Version = (gradle --version | Select-String 'Gradle ').ToString()
    if ($Version -notmatch '8\.14\.4') {
        Write-Warning "This project is configured for Gradle $RequiredGradle. Detected: $Version"
    }
    if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
        throw 'Python 3.13 is required by Chaquopy to compile the Python source. Install Python 3.13 first.'
    }
    py -3.13 --version
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.13 was not found.' }
    gradle --no-daemon assembleDebug
    if ($LASTEXITCODE -ne 0) { throw 'Android build failed.' }
    Write-Host "APK: $PSScriptRoot\app\build\outputs\apk\debug\app-debug.apk"
}
finally {
    Pop-Location
}
