#Requires -Version 5.1
# Isolated tests run offscreen unless -StatusBar is requested for the window check.
param(
    [string]$Adb = 'D:\leidian\LDPlayer14\adb.exe',
    [string]$Serial = 'emulator-5554',
    [string]$Python = (Join-Path $PSScriptRoot '..\..\.venv\Scripts\python.exe'),
    [string]$Jdk = $env:JAVA_HOME,
    [string]$Sdk = $env:ANDROID_HOME,
    [string]$PlatformJar,
    [string]$BuildTools,
    [switch]$Screenshots,
    [switch]$StarRail,
    [switch]$StatusBar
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
function Invoke-CheckedTool {
    param([string]$Tool)
    & $Tool @args
    if ($LASTEXITCODE -ne 0) { throw "$Tool failed ($LASTEXITCODE)" }
}
function Invoke-TestAdb {
    # Pass adb's -t directly to the executable, never through a cmdlet parameter binder.
    & $Adb -s $Serial @args
    if ($LASTEXITCODE -ne 0) { throw "adb $args failed ($LASTEXITCODE)" }
}

$package = 'cn.elaina.client.test'
$ports = @('tcp:15200','tcp:15201')
$owned = @()
$installed = $false
$fixture = $null
if ((Invoke-TestAdb get-state) -ne 'device') { throw "Device $Serial is offline" }
if (Invoke-TestAdb shell pm list packages -u $package) { throw "Test package already present. No changes made." }
if ((Invoke-TestAdb reverse --list) -match 'tcp:1520[01]\b') { throw 'Fixture ports already mapped. No changes made.' }
$stage = 'integration-' + [guid]::NewGuid().ToString('N')
$work = Join-Path $PSScriptRoot "build\$stage"
$sources = Join-Path $PSScriptRoot '..\src\cn\elaina\client'
$java = "$Jdk\bin\java.exe"
try {
    New-Item -ItemType Directory -Path "$work\classes", "$work\dex", "$work\assets" -Force | Out-Null
    Copy-Item -Path "$PSScriptRoot\..\assets\*" -Destination "$work\assets" -Recurse
    Copy-Item -LiteralPath "$PSScriptRoot\..\..\web\dist\favicon.png" -Destination "$work\assets\elaina.png"
    Copy-Item -LiteralPath "$PSScriptRoot\..\..\web\dist\assets\markdown.js" -Destination "$work\assets\markdown.js"
    Copy-Item -LiteralPath "$PSScriptRoot\..\..\web\dist\assets\messageLatex.js" -Destination "$work\assets\message-latex.js"
    Copy-Item -LiteralPath "$PSScriptRoot\..\..\web\dist\MathJax-LICENSE.txt" -Destination "$work\assets\MathJax-LICENSE.txt"
    Copy-Item -LiteralPath "$PSScriptRoot\..\..\web\dist\assets\messageVoice.worker.js" -Destination "$work\assets\voice-worker.js"
    Copy-Item -LiteralPath "$PSScriptRoot\..\..\web\dist\assets\silk.wasm","$PSScriptRoot\..\..\web\dist\silk-wasm-LICENSE.txt" -Destination "$work\assets"
    New-Item -ItemType Directory -Path "$work\res\values" -Force | Out-Null
    Copy-Item -LiteralPath "$PSScriptRoot\..\res\values\styles.xml" -Destination "$work\res\values\styles.xml"
    Invoke-CheckedTool "$BuildTools\aapt2.exe" compile --dir "$work\res" -o "$work\res.zip"
    Invoke-CheckedTool "$BuildTools\aapt2.exe" link -I $PlatformJar --manifest "$PSScriptRoot\AndroidManifest.xml" -A "$work\assets" -o "$work\base.apk" "$work\res.zip"
    $javaSources = (Get-ChildItem -LiteralPath $sources,$PSScriptRoot -Filter '*.java').FullName
    Invoke-CheckedTool "$Jdk\bin\javac.exe" -encoding UTF-8 --release 8 -classpath $PlatformJar -d "$work\classes" @javaSources
    Invoke-CheckedTool "$Jdk\bin\jar.exe" cf "$work\test.jar" -C "$work\classes" .
    Invoke-CheckedTool $java -cp "$BuildTools\lib\d8.jar" com.android.tools.r8.D8 --release --min-api 26 --lib $PlatformJar --output "$work\dex" "$work\test.jar"
    Invoke-CheckedTool "$Jdk\bin\jar.exe" uf "$work\base.apk" -C "$work\dex" classes.dex
    Invoke-CheckedTool "$BuildTools\zipalign.exe" -f 4 "$work\base.apk" "$work\aligned.apk"
    # An ephemeral signing identity for this single test run.
    Invoke-CheckedTool "$Jdk\bin\keytool.exe" -genkeypair -alias fixture -keyalg RSA -keysize 2048 -validity 2 -keystore "$work\test.p12" -storetype PKCS12 -storepass fixture-test -dname 'CN=Elaina Fixture'
    Invoke-CheckedTool $java -jar "$BuildTools\lib\apksigner.jar" sign --ks "$work\test.p12" --ks-pass pass:fixture-test --v4-signing-enabled false --out "$work\test.apk" "$work\aligned.apk"
    Invoke-CheckedTool $java -jar "$BuildTools\lib\apksigner.jar" verify "$work\test.apk"
    $info = New-Object System.Diagnostics.ProcessStartInfo
    $info.FileName = (Resolve-Path -LiteralPath $Python).Path
    $info.WorkingDirectory = $PSScriptRoot
    $info.Arguments = '-B -u server.py --managed'
    if ($StarRail) { $info.Arguments += ' --starrail' }
    $info.UseShellExecute = $false
    $info.WindowStyle = 'Hidden'
    $info.CreateNoWindow = $true
    $info.RedirectStandardInput = $true
    $info.RedirectStandardOutput = $true
    $fixture = [System.Diagnostics.Process]::Start($info)
    foreach ($port in $ports) {
        $ready = $fixture.StandardOutput.ReadLineAsync()
        if (!$ready.Wait(10000) -or $ready.Result -ne ('ElainaBot fixture at http://127.0.0.1:' + $port.Substring(4))) {
            throw "Fixture startup failed on $port"
        }
        Invoke-TestAdb reverse --no-rebind $port $port
        $owned += $port
    }
    if (Invoke-TestAdb shell pm list packages -u $package) { throw 'Test package already present' }
    $install = (Invoke-TestAdb install --streaming -R -t "$work\test.apk") -join ' '
    if ($install -notmatch 'Success') { throw "Test APK installation failed: $install" }
    $installed = $true
    $phases = @('links', 'login')
    if ($StatusBar) { $phases += 'statusbar' }
    $phases += @('embedded', 'resume', 'webview', 'panel')
    foreach ($phase in $phases) {
        $capture = if ($Screenshots) { 'yes' } else { 'no' }
        $result = (Invoke-TestAdb shell am instrument -w -e phase $phase -e screenshots $capture "$package/cn.elaina.client.IntegrationTest") -join " `n"
        Write-Output $result
        if ($result -notmatch "PASS $phase checks=") { throw "Integration test failed during $phase" }
        if ($Screenshots -and $phase -eq 'links') {
            Invoke-TestAdb pull "/sdcard/Android/data/$package/files/link-viewer.png" "$PSScriptRoot\build\link-viewer.png"
        }
        if ($Screenshots -and $phase -eq 'statusbar') {
            Invoke-TestAdb pull "/sdcard/Android/data/$package/files/window-messages.png" "$PSScriptRoot\build\window-messages.png"
        }
        if ($Screenshots -and $phase -eq 'webview') {
            foreach ($page in @('home-login','home-messages','home-contacts','contact-remark','home-analytics','home-extensions','ranks-phone','ranks-wide','latex','send-toolbar','send-types','send-ark','sent-cards','send-media',
                    'cos','cos-open','inline-cos','inline-cos-open','qq-images','record-card','record-details','keyboard-rows','chat-info','photo-echo','group-ids','group-access','group-management','avatar-mention','mention-lines','message-actions','message-center','message-mute')) {
                Invoke-TestAdb pull "/sdcard/Android/data/$package/files/$page.png" "$PSScriptRoot\build\$page.png"
            }
        }
        if ($Screenshots -and $phase -eq 'embedded') {
            if ($StarRail) {
                foreach ($page in @('starrail','starrail-adapted')) {
                    Invoke-TestAdb pull "/sdcard/Android/data/$package/files/$page.png" "$PSScriptRoot\build\$page.png"
                }
            }
            foreach ($page in @('catalog','module-original','module','manager','market-updating','voice-playing','bot-picker','notices','contacts','remarks','groups','private','contacts-page2','contacts-scrolled','message-member',
                    'messages','message-pin','statistics','stats-messages','stats-scenes','stats-active','stats-groups','stats-friends','stats-hourly','stats-recent')) {
                Invoke-TestAdb pull "/sdcard/Android/data/$package/files/$page.png" "$PSScriptRoot\build\$page.png"
            }
        }
    }
    $fixture.StandardInput.Close()
    if (!$fixture.WaitForExit(10000)) { throw 'Fixture shutdown timed out' }
    $log = $fixture.StandardOutput.ReadToEnd()
    foreach ($site in 0,1) {
        if ([regex]::Matches($log, "LOGOUT site=$site remaining=0").Count -ne 3) { throw "Missing server logout for site $site" }
    }
    Write-Output 'PASS both server sessions revoked'
} finally {
    $cleanupErrors = @()
    if ($installed) {
        try { Invoke-TestAdb uninstall $package } catch { $cleanupErrors += $_ }
    }
    foreach ($port in $owned) {
        try { Invoke-TestAdb reverse --remove $port } catch { $cleanupErrors += $_ }
    }
    if ($fixture) {
        if (!$fixture.HasExited) {
            $fixture.StandardInput.Close()
            if (!$fixture.WaitForExit(10000)) { $cleanupErrors += 'Fixture shutdown timed out' }
        }
        $fixture.Dispose()
    }
    if ((Test-Path -LiteralPath $work) -and (Resolve-Path -LiteralPath $work).Path -eq (Join-Path $PSScriptRoot "build\$stage")) {
        Remove-Item -LiteralPath $work -Recurse -Force
    }
    if ($cleanupErrors.Count) { throw ($cleanupErrors -join '; ') }
}
