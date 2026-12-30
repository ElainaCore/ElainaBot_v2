#Requires -Version 5.1
param(
    [Parameter(Mandatory)][string]$Work,
    [string]$FrameworkRoot,
    [switch]$ForTests
)
$ErrorActionPreference = 'Stop'

# APK builds only need these public assets, not a checkout of the server.
$assets = [ordered]@{
    'favicon.png'                  = 'elaina.png'
    'assets/markdown.js'           = 'markdown.js'
    'assets/messageLatex.js'       = 'message-latex.js'
    'MathJax-LICENSE.txt'          = 'MathJax-LICENSE.txt'
    'assets/messageVoice.worker.js' = 'voice-worker.js'
    'assets/silk.wasm'             = 'silk.wasm'
    'silk-wasm-LICENSE.txt'        = 'silk-wasm-LICENSE.txt'
}
if (!$FrameworkRoot) {
    # Pin the shared resources so the same app revision builds offline in a full clone.
    $revision = '109c479c05b86860ab93537f1022adb5729a67f8'
    $paths = if ($ForTests) {
        'web/dist', 'core/silk_converter/win-x64'
    } else {
        $assets.Keys | ForEach-Object { "web/dist/$_" }
    }
    $archive = Join-Path $Work 'resources.zip'
    $FrameworkRoot = Join-Path $Work 'resources'
    git -C "$PSScriptRoot\.." archive --format=zip -o $archive $revision -- @paths
    if ($LASTEXITCODE) {
        throw "Missing shared resources at $revision. Use a full Git clone or pass -FrameworkRoot with a main checkout."
    }
    Expand-Archive -LiteralPath $archive -DestinationPath $FrameworkRoot
}
$FrameworkRoot = (Resolve-Path -LiteralPath $FrameworkRoot).Path
$dist = Join-Path $FrameworkRoot 'web\dist'
Copy-Item -Path "$PSScriptRoot\assets\*" -Destination "$Work\assets" -Recurse
foreach ($item in $assets.GetEnumerator()) {
    Copy-Item -LiteralPath (Join-Path $dist $item.Key) -Destination (Join-Path "$Work\assets" $item.Value)
}
if ($ForTests) { $FrameworkRoot }
