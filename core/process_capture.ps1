param(
    [Parameter(Mandatory=$true)][string]$ImagePath,
    [Parameter(Mandatory=$true)][double]$GridLeft,
    [Parameter(Mandatory=$true)][double]$GridTop,
    [Parameter(Mandatory=$true)][double]$GridWidth,
    [Parameter(Mandatory=$true)][double]$GridHeight,
    [Parameter(Mandatory=$true)][double]$FrameWidth,
    [Parameter(Mandatory=$true)][double]$FrameHeight
)

$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Drawing
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Graphics.Imaging.BitmapDecoder, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime]

$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
    $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and
    $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
} | Select-Object -First 1

function Wait-WinRt($Operation, [type]$ResultType) {
    $task = $asTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
    $task.Wait()
    return $task.Result
}

$source = $null
$grid = $null
$header = $null
$memory = $null
$randomAccess = $null
$bitmap = $null
try {
    $source = [System.Drawing.Bitmap]::FromFile($ImagePath)
    if ($FrameWidth -le 0 -or $FrameHeight -le 0) { throw 'Invalid screenshot dimensions' }
    $scaleX = $source.Width / $FrameWidth
    $scaleY = $source.Height / $FrameHeight
    $left = [int][Math]::Round($GridLeft * $scaleX)
    $top = [int][Math]::Round($GridTop * $scaleY)
    $width = [int][Math]::Round($GridWidth * $scaleX)
    $height = [int][Math]::Round($GridHeight * $scaleY)
    if ($left -lt 0 -or $top -le 0 -or $width -le 0 -or $height -le 0 -or
        $left + $width -gt $source.Width -or $top + $height -gt $source.Height) {
        throw 'Grid bounds fall outside the captured image'
    }
    $basePath = Join-Path ([IO.Path]::GetDirectoryName($ImagePath)) ([IO.Path]::GetFileNameWithoutExtension($ImagePath))
    $gridPath = $basePath + '_grid.png'
    $textPath = $basePath + '_instructions.txt'
    $gridRect = New-Object System.Drawing.Rectangle($left, $top, $width, $height)
    $grid = $source.Clone($gridRect, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $grid.Save($gridPath, [System.Drawing.Imaging.ImageFormat]::Png)

    $headerRect = New-Object System.Drawing.Rectangle(0, 0, $source.Width, $top)
    $header = $source.Clone($headerRect, [System.Drawing.Imaging.PixelFormat]::Format32bppArgb)
    $memory = New-Object IO.MemoryStream
    $header.Save($memory, [System.Drawing.Imaging.ImageFormat]::Png)
    $memory.Position = 0
    $randomAccess = [System.IO.WindowsRuntimeStreamExtensions]::AsRandomAccessStream($memory)
    $decoder = Wait-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($randomAccess)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Wait-WinRt ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $language = New-Object Windows.Globalization.Language('en-US')
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
    if ($null -eq $engine) { throw 'Windows English OCR language pack is unavailable' }
    $result = Wait-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $text = ($result.Lines | ForEach-Object { $_.Text }) -join [Environment]::NewLine
    if ([string]::IsNullOrWhiteSpace($text)) { throw 'OCR did not recognize any instruction text' }
    [IO.File]::WriteAllText($textPath, $text, (New-Object Text.UTF8Encoding($false)))
    @{grid=$gridPath; instructions=$textPath} | ConvertTo-Json -Compress
}
finally {
    if ($null -ne $bitmap) { $bitmap.Dispose() }
    if ($null -ne $randomAccess) { $randomAccess.Dispose() }
    if ($null -ne $memory) { $memory.Dispose() }
    if ($null -ne $header) { $header.Dispose() }
    if ($null -ne $grid) { $grid.Dispose() }
    if ($null -ne $source) { $source.Dispose() }
}
