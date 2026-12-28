param(
    [Parameter(Mandatory = $true)]
    [ValidatePattern("^\d+\.\d+\.\d+$")]
    [string]$Version,

    [string]$Notes = "",
    [string]$NotesFile = "",
    [bool]$CarryOver = $true
)

$ErrorActionPreference = "Stop"

$Root = $PSScriptRoot
$Python = Join-Path $Root ".venv\Scripts\python.exe"
$GuardScript = Join-Path $Root "scripts\release_assets_guard.py"
$AppPy = Join-Path $Root "app.py"
$IssPath = Join-Path $Root "NetDrop.iss"
# Bundle local --onedir (STRICTEMENT local développeur — JAMAIS uploadé sur GitHub Releases)
$ExePath = Join-Path $Root "dist\NetDrop\NetDrop.exe"
$ThemeBluePath = Join-Path $Root "dist\NetDrop\_internal\customtkinter\assets\themes\blue.json"
# Seul asset Windows autorisé sur GitHub Releases
$SetupPath = Join-Path $Root "dist\NetDrop_Setup.exe"
$Tag = "v$Version"
$Repo = "Emmanuel-le-geek/NetDrop"

if (-not (Test-Path $Python)) {
    throw "Python .venv introuvable : $Python"
}
if (-not (Test-Path $GuardScript)) {
    throw "Script garde-fou introuvable : $GuardScript"
}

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

Write-Host "==> 0/5 Test P2P WebRTC bidirectionnel obligatoire (Android <-> PC)..." -ForegroundColor Cyan
& $Python (Join-Path $Root "tests\test_p2p_bidirectional.py")
if ($LASTEXITCODE -ne 0) {
    throw "Échec du test P2P bidirectionnel obligatoire (code $LASTEXITCODE) — release bloquée."
}

Write-Host "==> 1/5 Mise à jour de APP_VERSION ($Version) dans app.py, NetDrop.iss, Android et package.json" -ForegroundColor Cyan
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

Write-Host "==> 2/5 Compilation locale --onedir (dist\NetDrop\NetDrop.exe — non uploadée)..." -ForegroundColor Cyan
& (Join-Path $Root "build_exe.ps1")
if (-not (Test-Path $ExePath)) {
    throw "Échec : $ExePath introuvable après compilation."
}
if (-not (Test-Path $ThemeBluePath)) {
    throw "Échec : thèmes CustomTkinter manquants dans dist\NetDrop\_internal\."
}

Write-Host "==> 3/5 Compilation de NetDrop_Setup.exe via Inno Setup..." -ForegroundColor Cyan
& $IsccPath "/DAppVersion=$Version" $IssPath
if ($LASTEXITCODE -ne 0 -or -not (Test-Path $SetupPath)) {
    throw "Échec de compilation Inno Setup (code $LASTEXITCODE)."
}

# Garde-fou anti-portable strict AVANT tout upload
& $Python $GuardScript validate $SetupPath
if ($LASTEXITCODE -ne 0) {
    throw "Garde-fou d'assets refusé pour $SetupPath."
}

# Préparer les notes dans un fichier temporaire UTF-8 sans BOM (évite tout bug d'échappement inline)
$tmpNotesFile = Join-Path $env:TEMP ("netdrop_release_notes_{0}_{1}.md" -f $Version, [guid]::NewGuid().ToString("N"))
$PushDir = $false
try {
    if ($NotesFile -and (Test-Path $NotesFile)) {
        $resolvedNotes = Get-Content -Path $NotesFile -Raw -Encoding UTF8
    } elseif ($Notes) {
        $resolvedNotes = $Notes
    } else {
        $resolvedNotes = "Mise à jour NetDrop v$Version."
    }
    [System.IO.File]::WriteAllText($tmpNotesFile, $resolvedNotes, [System.Text.UTF8Encoding]::new($false))

    Write-Host "==> 4/5 Commit et push vers GitHub (main)..." -ForegroundColor Cyan
    Push-Location $Root
    $PushDir = $true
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

    Write-Host "==> 5/5 Création/mise à jour de la GitHub Release $Tag et upload de NetDrop_Setup.exe..." -ForegroundColor Cyan
    gh release view $Tag --repo $Repo *> $null
    if ($LASTEXITCODE -ne 0) {
        gh release create $Tag --repo $Repo --title "NetDrop $Tag" --notes-file $tmpNotesFile
        if ($LASTEXITCODE -ne 0) { throw "Échec gh release create." }
    } else {
        Write-Host "Release $Tag déjà existante : attachement de NetDrop_Setup.exe sans supprimer les autres assets." -ForegroundColor Yellow
    }

    gh release upload $Tag $SetupPath --repo $Repo --clobber
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Retry upload via curl HTTP/1.1..." -ForegroundColor Yellow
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
    }

    if ($CarryOver) {
        Write-Host "==> Report automatique des assets manquants des autres plateformes..." -ForegroundColor Cyan
        & $Python $GuardScript carry-over --repo $Repo --tag $Tag
        if ($LASTEXITCODE -ne 0) { throw "Échec carry-over des assets manquants." }
    }
} finally {
    if ($PushDir) { Pop-Location }
    Remove-Item $tmpNotesFile -Force -ErrorAction SilentlyContinue
}

Write-Host "Release $Tag (NetDrop_Setup.exe uniquement pour Windows + carry-over) publiée avec succès !" -ForegroundColor Green
Write-Host "URL : https://github.com/$Repo/releases/tag/$Tag" -ForegroundColor Green
