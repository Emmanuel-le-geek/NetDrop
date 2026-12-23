param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern("^\d+\.\d+\.\d+$")]
    [string]$Version,

    [string]$Notes = "Mise à jour NetDrop v$Version."
)

$ErrorActionPreference = "Stop"

$Root = $PSScriptRoot
$AppPy = Join-Path $Root "app.py"
$IssPath = Join-Path $Root "NetDrop.iss"
$ExePath = Join-Path $Root "dist\NetDrop.exe"
$SetupPath = Join-Path $Root "dist\NetDrop_Setup.exe"
$Tag = "v$Version"
$Repo = "Emmanuel-le-geek/NetDrop"

# Localiser Inno Setup (ISCC.exe)
$IsccCandidates = @(
    "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
    "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    "C:\Program Files\Inno Setup 6\ISCC.exe"
)
$IsccPath = $null
$cmdIscc = Get-Command ISCC.exe -ErrorAction SilentlyContinue
if ($cmdIscc) {
    $IsccPath = $cmdIscc.Source
} else {
    foreach ($candidate in $IsccCandidates) {
        if (Test-Path $candidate) {
            $IsccPath = $candidate
            break
        }
    }
}
if (-not $IsccPath) {
    throw "ISCC.exe (Inno Setup 6) introuvable. Installez Inno Setup 6 avant de publier."
}

Write-Host "==> 1/5 Mise à jour de APP_VERSION ($Version) dans app.py et NetDrop.iss" -ForegroundColor Cyan
$appContent = Get-Content -Path $AppPy -Raw -Encoding UTF8
$appUpdated = [regex]::Replace($appContent, 'APP_VERSION\s*=\s*"[^"]+"', "APP_VERSION = `"$Version`"", 1)
if ($appUpdated -notmatch "APP_VERSION\s*=\s*`"$Version`"") {
    throw "Impossible de vérifier APP_VERSION = `"$Version`" dans app.py"
}
[System.IO.File]::WriteAllText($AppPy, $appUpdated, [System.Text.UTF8Encoding]::new($false))

$issContent = Get-Content -Path $IssPath -Raw -Encoding UTF8
$issUpdated = [regex]::Replace($issContent, '#define AppVersion\s+"[^"]+"', "#define AppVersion `"$Version`"", 1)
[System.IO.File]::WriteAllText($IssPath, $issUpdated, [System.Text.UTF8Encoding]::new($false))

# Synchroniser également la version mobile Android (web-mobile/app.js + android/app/build.gradle + package.json)
$MobileJs = Join-Path $Root "web-mobile\app.js"
if (Test-Path $MobileJs) {
    $mjContent = Get-Content -Path $MobileJs -Raw -Encoding UTF8
    $mjUpdated = [regex]::Replace($mjContent, 'var APP_VERSION\s*=\s*"[^"]+";', "var APP_VERSION = `"$Version`";", 1)
    [System.IO.File]::WriteAllText($MobileJs, $mjUpdated, [System.Text.UTF8Encoding]::new($false))
}
$GradlePath = Join-Path $Root "android\app\build.gradle"
if (Test-Path $GradlePath) {
    $vParts = $Version.Split(".")
    $vCode = ([int]$vParts[0] * 10000) + ([int]$vParts[1] * 100) + [int]$vParts[2]
    $grContent = Get-Content -Path $GradlePath -Raw -Encoding UTF8
    if ($grContent -match 'System\.getenv\("APP_VERSION"\)\s*\?:\s*"[^"]+"') {
        $grContent = [regex]::Replace($grContent, 'System\.getenv\("APP_VERSION"\)\s*\?:\s*"[^"]+"', "System.getenv(`"APP_VERSION`") ?: `"$Version`"", 1)
    } else {
        $grContent = [regex]::Replace($grContent, 'versionCode\s+\d+', "versionCode $vCode", 1)
        $grContent = [regex]::Replace($grContent, 'versionName\s+"[^"]+"', "versionName `"$Version`"", 1)
    }
    [System.IO.File]::WriteAllText($GradlePath, $grContent, [System.Text.UTF8Encoding]::new($false))
}
$PkgJson = Join-Path $Root "package.json"
if (Test-Path $PkgJson) {
    $pjContent = Get-Content -Path $PkgJson -Raw -Encoding UTF8
    $pjUpdated = [regex]::Replace($pjContent, '"version"\s*:\s*"[^"]+"', "`"version`": `"$Version`"", 1)
    [System.IO.File]::WriteAllText($PkgJson, $pjUpdated, [System.Text.UTF8Encoding]::new($false))
}

# Vérification anti-boucle : le tag vX.Y.Z doit correspondre exactement à APP_VERSION
$verifyApp = Get-Content -Path $AppPy -Raw -Encoding UTF8
if ($verifyApp -notmatch "APP_VERSION\s*=\s*`"$([regex]::Escape($Version))`"") {
    throw "Incohérence détectée : APP_VERSION ne correspond pas au tag $Tag !"
}

Write-Host "==> 2/5 Compilation de NetDrop.exe via PyInstaller..." -ForegroundColor Cyan
& (Join-Path $Root "build_exe.ps1")
if (-not (Test-Path $ExePath)) {
    throw "Échec : $ExePath introuvable après compilation."
}

Write-Host "==> 3/5 Compilation de NetDrop_Setup.exe via Inno Setup..." -ForegroundColor Cyan
& $IsccPath "/DAppVersion=$Version" $IssPath
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $SetupPath)) {
    throw "Échec de compilation Inno Setup (code $LASTEXITCODE)."
}

Write-Host "==> 4/5 Commit et push vers GitHub (main)..." -ForegroundColor Cyan
Push-Location $Root
try {
    git add -A
    git commit -m "Release $Tag"
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Aucun changement supplémentaire à commiter (poursuite de la release)." -ForegroundColor Yellow
    }
    gh auth setup-git | Out-Null
    git push origin main
    if ($LASTEXITCODE -ne 0) {
        $env:GH_TOKEN = (gh auth token)
        git -c "credential.helper=!f() { echo username=x-access-token; echo password=$env:GH_TOKEN; }; f" push origin main
        if ($LASTEXITCODE -ne 0) { throw "Échec git push." }
    }

    Write-Host "==> 5/5 Création de la GitHub Release $Tag et upload de NetDrop_Setup.exe..." -ForegroundColor Cyan
    gh release create $Tag --repo $Repo --title "NetDrop $Tag" --notes $Notes
    if ($LASTEXITCODE -ne 0) { throw "Échec gh release create." }

    $relJson = gh release view $Tag --repo $Repo --json uploadUrl | ConvertFrom-Json
    $uploadBase = ($relJson.uploadUrl -replace "\{.*\}$", "")
    $uploadUrl = "${uploadBase}?name=NetDrop_Setup.exe"
    $token = gh auth token
    $tmpResp = Join-Path $env:TEMP "gh_setup_upload_$Version.json"
    curl.exe -sS -f --retry 3 --retry-delay 3 --http1.1 --max-time 600 -X POST `
        -H "Authorization: Bearer $token" `
        -H "Content-Type: application/octet-stream" `
        --data-binary "@$SetupPath" `
        "$uploadUrl" | Out-File -FilePath $tmpResp -Encoding utf8
    if ($LASTEXITCODE -ne 0) { throw "Échec upload curl NetDrop_Setup.exe." }
    Remove-Item $tmpResp -Force -ErrorAction SilentlyContinue
} finally {
    Pop-Location
}

Write-Host "Release $Tag (NetDrop_Setup.exe) publiée avec succès !" -ForegroundColor Green
Write-Host "URL : https://github.com/$Repo/releases/tag/$Tag" -ForegroundColor Green
