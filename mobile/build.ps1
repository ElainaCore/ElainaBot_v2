#Requires -Version 5.1
param(
    [string]$Jdk = $env:JAVA_HOME,
    [string]$Sdk = $env:ANDROID_HOME,
    [string]$PlatformJar,
    [string]$BuildTools,
    [string]$SigningDir = (Join-Path $env:LOCALAPPDATA 'ElainaClient\signing')
)
$ErrorActionPreference = 'Stop'
$local = Join-Path $env:USERPROFILE 'tools\android'
if (!$Jdk) { $Jdk = (Get-ChildItem $local -Directory -Filter 'jdk-17*' | Select-Object -First 1).FullName }
if (!$Sdk) { $Sdk = Join-Path $env:LOCALAPPDATA 'Android\Sdk' }
if (!$PlatformJar) {
    $PlatformJar = Join-Path $Sdk 'platforms\android-34\android.jar'
    if (!(Test-Path -LiteralPath $PlatformJar)) { $PlatformJar = Join-Path $local 'p34\android-34\android.jar' }
}
if (!$BuildTools) {
    $BuildTools = Join-Path $Sdk 'build-tools\34.0.0'
    if (!(Test-Path -LiteralPath $BuildTools)) { $BuildTools = Join-Path $local 'bt34\android-14' }
}
foreach ($path in @("$Jdk\bin\javac.exe", $PlatformJar, "$BuildTools\aapt2.exe")) {
    if (!(Test-Path -LiteralPath $path)) { throw "Missing Android build dependency $path" }
}
function Invoke-BuildTool {
    param([string]$Tool)
    & $Tool @args
    if ($LASTEXITCODE -ne 0) { throw "$Tool failed ($LASTEXITCODE)" }
}
Push-Location $PSScriptRoot
try {
    $out = Join-Path $PSScriptRoot 'build'
    $work = Join-Path $out "stage-$PID"
    $classes = Join-Path $work 'classes'
    New-Item -ItemType Directory -Force -Path $classes, "$work\dex", "$work\assets", $SigningDir | Out-Null
    Copy-Item -Path 'assets\*' -Destination "$work\assets" -Recurse
    Copy-Item -LiteralPath '..\web\dist\favicon.png' -Destination "$work\assets\elaina.png"
    Copy-Item -LiteralPath '..\web\dist\assets\markdown.js' -Destination "$work\assets\markdown.js"
    Copy-Item -LiteralPath '..\web\dist\assets\messageLatex.js' -Destination "$work\assets\message-latex.js"
    Copy-Item -LiteralPath '..\web\dist\MathJax-LICENSE.txt' -Destination "$work\assets\MathJax-LICENSE.txt"
    Copy-Item -LiteralPath '..\web\dist\assets\messageVoice.worker.js' -Destination "$work\assets\voice-worker.js"
    Copy-Item -LiteralPath '..\web\dist\assets\silk.wasm','..\web\dist\silk-wasm-LICENSE.txt' -Destination "$work\assets"
    # The Android launcher and the local login page share the framework's original logo.
    Copy-Item -LiteralPath 'res' -Destination "$work\res" -Recurse
    New-Item -ItemType Directory -Force -Path "$work\res\drawable-nodpi" | Out-Null
    Copy-Item -LiteralPath "$work\assets\elaina.png" -Destination "$work\res\drawable-nodpi\framework_logo.png"
    Invoke-BuildTool "$BuildTools\aapt2.exe" compile --no-crunch --dir "$work\res" -o "$work\res.zip"
    Invoke-BuildTool "$BuildTools\aapt2.exe" link -I $PlatformJar --manifest AndroidManifest.xml -A "$work\assets" -o "$work\base.apk" "$work\res.zip"
    $sources = (Get-ChildItem src -Filter '*.java' -Recurse).FullName
    Invoke-BuildTool "$Jdk\bin\javac.exe" -encoding UTF-8 --release 8 -classpath $PlatformJar -d $classes @sources
    Invoke-BuildTool "$Jdk\bin\jar.exe" cf "$work\app.jar" -C $classes .
    Invoke-BuildTool "$Jdk\bin\java.exe" -cp "$BuildTools\lib\d8.jar" com.android.tools.r8.D8 --release --min-api 26 --lib $PlatformJar --output "$work\dex" "$work\app.jar"
    Invoke-BuildTool "$Jdk\bin\jar.exe" uf "$work\base.apk" -C "$work\dex" classes.dex
    Invoke-BuildTool "$BuildTools\zipalign.exe" -f 4 "$work\base.apk" "$work\aligned.apk"

    # Keep the update signing identity outside the repository and the application.
    $store = Join-Path $SigningDir 'client.p12'
    $password = Join-Path $SigningDir 'password.txt'
    if (!(Test-Path -LiteralPath $store)) {
        $bytes = New-Object Byte[] 32
        $rand = [Security.Cryptography.RandomNumberGenerator]::Create()
        $rand.GetBytes($bytes)
        $rand.Dispose()
        [IO.File]::WriteAllText($password,[Convert]::ToBase64String($bytes))
        Invoke-BuildTool "$Jdk\bin\keytool.exe" -genkeypair -alias elaina -keyalg RSA -keysize 3072 -validity 10000 -keystore $store -storetype PKCS12 '-storepass:file' $password -dname 'CN=Elaina Android'
    }
    $version = ([xml](Get-Content -LiteralPath 'AndroidManifest.xml' -Raw)).manifest.versionName
    $apk = Join-Path $out "Elaina-$version.apk"
    Invoke-BuildTool "$Jdk\bin\java.exe" -jar "$BuildTools\lib\apksigner.jar" sign --ks $store --ks-pass "file:$password" --v4-signing-enabled false --out $apk "$work\aligned.apk"
    Invoke-BuildTool "$Jdk\bin\java.exe" -jar "$BuildTools\lib\apksigner.jar" verify --verbose $apk
    Invoke-BuildTool "$BuildTools\zipalign.exe" -c 4 $apk
    Get-FileHash -Algorithm SHA256 -LiteralPath $apk
} finally {
    Pop-Location
    if ($work -and $work -eq (Join-Path $PSScriptRoot "build\stage-$PID") -and (Test-Path -LiteralPath $work)) {
        Remove-Item -LiteralPath $work -Recurse -Force
    }
}
