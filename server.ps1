# RVT -> GLB local server (fallback, no Python required).
# Serves web/index.html, runs bin/cli/RVTconverter.exe on POST /convert.
# Binds to 127.0.0.1 only. Close the window to stop.

param(
    [int]$Port = 8765,
    [switch]$Open
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
$Web = Join-Path $Root 'web'
$Preview = Join-Path $Root 'preview'
$Exe = Join-Path $Root 'bin\cli\RVTconverter.exe'
$Work = Join-Path $env:TEMP 'rvt2glb-web'

if (-not (Test-Path -LiteralPath $Exe)) {
    Write-Host "[错误] 找不到转换引擎：$Exe" -ForegroundColor Red
    exit 1
}

# fresh working area
if (Test-Path -LiteralPath $Work) { Remove-Item -LiteralPath $Work -Recurse -Force -ErrorAction SilentlyContinue }
New-Item -ItemType Directory -Force -Path $Work | Out-Null

$Jobs = @{}
$LogFile = Join-Path $Root "server.log"
function Log([string]$m) {
    try { Add-Content -LiteralPath $LogFile -Value ("[{0}] {1}" -f (Get-Date -Format "HH:mm:ss"), $m) -Encoding UTF8 } catch { }
}

function Human([long]$n) {
    if ($n -gt 1073741824) { return ('{0:N2} GB' -f ($n / 1073741824)) }
    if ($n -gt 1048576) { return ('{0:N1} MB' -f ($n / 1048576)) }
    return ('{0} KB' -f [math]::Max(1, [math]::Round($n / 1024)))
}

function Write-Response($stream, [string]$status, [string]$ctype, [byte[]]$body, [string]$extraHeaders = '') {
    $head = "HTTP/1.0 $status`r`nContent-Type: $ctype`r`nContent-Length: $($body.Length)`r`nCache-Control: no-store`r`nConnection: close`r`n$extraHeaders`r`n"
    $hb = [System.Text.Encoding]::ASCII.GetBytes($head)
    $stream.Write($hb, 0, $hb.Length)
    if ($body.Length -gt 0) { $stream.Write($body, 0, $body.Length) }
    $stream.Flush()
}

function Send-Json($stream, $obj, [string]$status = '200 OK') {
    $json = $obj | ConvertTo-Json -Depth 6 -Compress
    $bytes = [System.Text.Encoding]::UTF8.GetBytes($json)
    Write-Response $stream $status 'application/json; charset=utf-8' $bytes
}

function Read-Headers($stream) {
    $sb = New-Object System.Text.StringBuilder
    $prev = 0
    while ($true) {
        $b = $stream.ReadByte()
        if ($b -lt 0) { break }
        [void]$sb.Append([char]$b)
        $len = $sb.Length
        if ($b -eq 10 -and $len -ge 4) {
            $tail = $sb.ToString($len - 4, 2)
            if ($tail -eq "`r`n") { break }
            if ($len -ge 3) {
                $t2 = $sb.ToString($len - 3, 2)
                if ($t2 -eq "`r`n" -and $sb[$len - 4] -eq "`n") { break }
            }
        }
        if ($len -gt 65536) { break }
    }
    return $sb.ToString()
}

function Get-Query([string]$path) {
    $q = @{}
    $i = $path.IndexOf('?')
    if ($i -lt 0) { return @{ path = $path; query = $q } }
    $qsb = $path.Substring($i + 1)
    foreach ($pair in $qsb.Split('&')) {
        if (-not $pair) { continue }
        $kv = $pair.Split('=', 2)
        $k = [System.Uri]::UnescapeDataString($kv[0])
        $v = if ($kv.Length -gt 1) { [System.Uri]::UnescapeDataString($kv[1]) } else { '' }
        $q[$k] = $v
    }
    return @{ path = $path.Substring(0, $i); query = $q }
}

function Handle-Convert($stream, $headers, [hashtable]$query) {
    $len = 0
    foreach ($line in $headers -split "`r`n") {
        if ($line -match '^(?i)Content-Length:\s*(\d+)') { $len = [long]$matches[1] }
    }
    if ($len -le 0) { Send-Json $stream @{ ok = $false; error = '没有收到文件内容' } '400 Bad Request'; return }

    $name = if ($query.name) { [System.IO.Path]::GetFileName($query.name) } else { 'model.rvt' }
    if (-not $name) { $name = 'model.rvt' }

    $job = 'job_' + [DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()
    $jobDir = Join-Path $Work $job
    New-Item -ItemType Directory -Force -Path $jobDir | Out-Null
    $src = Join-Path $jobDir $name
    $outDir = Join-Path $jobDir 'out'

    # stream the body straight to disk
    $fs = [System.IO.File]::Create($src)
    $buf = New-Object byte[] 1048576
    $left = $len
    try {
        while ($left -gt 0) {
            $want = [int][math]::Min($buf.Length, $left)
            $read = $stream.Read($buf, 0, $want)
            if ($read -le 0) { break }
            $fs.Write($buf, 0, $read)
            $left -= $read
        }
    } finally {
        $fs.Close()
    }

    $cliArgs = @($src, '-o', $outDir, '--out-name', 'auto', '--csv')
    if ($query.appearance -eq 'neutral') { $cliArgs += '--neutral' }
    if ($query.tess -eq 'coarse') { $cliArgs += @('--tessellation', 'coarse') }
    if ($query.ifc -eq '1') { $cliArgs += '--ifc' }
    if ($query.props -eq '1') { $cliArgs += '--properties' }
    if ($query.gltf -eq '1') { $cliArgs += '--gltf' }

    $sw = [System.Diagnostics.Stopwatch]::StartNew()
    $out = & $Exe @cliArgs 2>&1
    $code = $LASTEXITCODE
    $sw.Stop()
    $log = (@($out) -join "`n")

    if (($code -ne 0 -and $code -ne 2) -or -not (Test-Path -LiteralPath $outDir)) {
        Send-Json $stream @{ ok = $false; error = "转换失败（退出码 $code）"; log = $log } '500 Internal Server Error'
        return
    }

    $files = @()
    foreach ($f in Get-ChildItem -LiteralPath $outDir -File | Sort-Object Name) {
        $files += @{ name = $f.Name; size = $f.Length; sizeText = (Human $f.Length); isGlb = ($f.Name -like '*.glb') }
    }
    $files = @($files | Sort-Object { -not $_.isGlb }, { $_.name })

    $stats = @{}
    $summary = Join-Path $outDir 'summary.json'
    if (Test-Path -LiteralPath $summary) {
        try {
            $s = Get-Content -LiteralPath $summary -Raw -Encoding UTF8 | ConvertFrom-Json
            $stats = @{ elements = $s.totals.active_elements; mesh = $s.totals.mesh_elements; triangles = $s.totals.triangles }
        } catch { }
    }

    $Jobs[$job] = $outDir
    if ($Jobs.Count -gt 12) {
        $old = $Jobs.Keys | Select-Object -First 1
        Remove-Item -LiteralPath (Split-Path -Parent $Jobs[$old]) -Recurse -Force -ErrorAction SilentlyContinue
        $Jobs.Remove($old)
    }

    $payload = @{
        ok = $true; job = $job; elapsed = [math]::Round($sw.Elapsed.TotalSeconds, 1)
        files = $files; stats = $stats; log = $log.Trim()
    }
    Send-Json $stream $payload
}

function Handle-Chunk($stream, [hashtable]$query) {
    $job = $query.job
    $file = $query.file
    if (-not $job -or -not $file -or -not $Jobs.ContainsKey($job) -or [System.IO.Path]::GetFileName($file) -ne $file) {
        Send-Json $stream @{ ok = $false; error = '无效的下载请求' } '400 Bad Request'; return
    }
    $path = Join-Path $Jobs[$job] $file
    if (-not (Test-Path -LiteralPath $path)) {
        Send-Json $stream @{ ok = $false; error = '文件不存在' } '404 Not Found'; return
    }
    $size = (Get-Item -LiteralPath $path).Length
    $off = [long]0
    $len = [int]1048576
    if ($query.offset) { [void][long]::TryParse($query.offset, [ref]$off) }
    if ($query.len) { [void][int]::TryParse($query.len, [ref]$len) }
    if ($off -lt 0) { $off = 0 }
    if ($len -lt 1) { $len = 1048576 }
    if ($len -gt 8388608) { $len = 8388608 }
    if ($off -ge $size) {
        Send-Json $stream @{ ok = $false; error = '偏移超出文件' } '416 Requested Range Not Satisfiable'; return
    }
    if ($off + $len -gt $size) { $len = [int]($size - $off) }

    $fs = [System.IO.File]::OpenRead($path)
    $buf = New-Object byte[] $len
    $got = 0
    try {
        [void]$fs.Seek($off, [System.IO.SeekOrigin]::Begin)
        while ($got -lt $len) {
            $r = $fs.Read($buf, $got, $len - $got)
            if ($r -le 0) { break }
            $got += $r
        }
    } finally { $fs.Close() }
    if ($got -lt 1) {
        Send-Json $stream @{ ok = $false; error = '读取失败' } '500 Internal Server Error'; return
    }
    if ($got -ne $len) { $buf = [byte[]]$buf[0..($got - 1)] }

    $head = "HTTP/1.0 200 OK`r`nContent-Type: application/octet-stream`r`nContent-Length: $($buf.Length)`r`nX-Total-Size: $size`r`nX-Offset: $off`r`nCache-Control: no-store`r`nConnection: close`r`n`r`n"
    $hb = [System.Text.Encoding]::ASCII.GetBytes($head)
    $stream.Write($hb, 0, $hb.Length)
    $stream.Write($buf, 0, $buf.Length)
    $stream.Flush()
}

function Handle-Download($stream, [hashtable]$query, $client) {
    $job = $query.job
    $file = $query.file
    if (-not $job -or -not $file -or -not $Jobs.ContainsKey($job) -or [System.IO.Path]::GetFileName($file) -ne $file) {
        Send-Json $stream @{ ok = $false; error = '无效的下载请求' } '400 Bad Request'; return
    }
    $path = Join-Path $Jobs[$job] $file
    if (-not (Test-Path -LiteralPath $path)) {
        Send-Json $stream @{ ok = $false; error = '文件不存在' } '404 Not Found'; return
    }
    $info = Get-Item -LiteralPath $path
    $head = "HTTP/1.0 200 OK`r`nContent-Type: application/octet-stream`r`nContent-Length: $($info.Length)`r`nContent-Disposition: attachment; filename=`"$file`"`r`nConnection: close`r`n`r`n"
    $hb = [System.Text.Encoding]::UTF8.GetBytes($head)
    $stream.Write($hb, 0, $hb.Length)
    $fs = [System.IO.File]::OpenRead($path)
    $buf = New-Object byte[] 1048576
    try {
        while (($read = $fs.Read($buf, 0, $buf.Length)) -gt 0) {
            $stream.Write($buf, 0, $read)
        }
    } finally { $fs.Close() }
    $stream.Flush()
    try { $client.Client.Shutdown([System.Net.Sockets.SocketShutdown]::Send) } catch { }
}

function Get-PreviewMime([string]$name) {
    $ext = [System.IO.Path]::GetExtension($name).ToLowerInvariant()
    switch ($ext) {
        '.html' { return 'text/html; charset=utf-8' }
        '.js'   { return 'application/javascript; charset=utf-8' }
        '.css'  { return 'text/css; charset=utf-8' }
        '.json' { return 'application/json; charset=utf-8' }
        '.wasm' { return 'application/wasm' }
        '.png'  { return 'image/png' }
        '.jpg'  { return 'image/jpeg' }
        '.jpeg' { return 'image/jpeg' }
        '.webp' { return 'image/webp' }
        '.glb'  { return 'model/gltf-binary' }
        '.gltf' { return 'model/gltf+json' }
        default { return 'application/octet-stream' }
    }
}

function Handle-Preview($stream, [string]$rel) {
    if (-not $rel) { $rel = 'index.html' }
    $rel = $rel.Replace('/', '\')
    $base = [System.IO.Path]::GetFullPath($Preview)
    try { $full = [System.IO.Path]::GetFullPath((Join-Path $base $rel)) }
    catch { Send-Json $stream @{ ok = $false; error = '无效路径' } '403 Forbidden'; return }
    $safe = $full.Equals($base, [System.StringComparison]::OrdinalIgnoreCase) -or
            $full.StartsWith($base + '\', [System.StringComparison]::OrdinalIgnoreCase)
    if (-not $safe) { Send-Json $stream @{ ok = $false; error = '无效路径' } '403 Forbidden'; return }
    if (-not (Test-Path -LiteralPath $full -PathType Leaf)) {
        Send-Json $stream @{ ok = $false; error = '文件不存在' } '404 Not Found'; return
    }
    $bytes = [System.IO.File]::ReadAllBytes($full)
    Write-Response $stream '200 OK' (Get-PreviewMime $full) $bytes
}

# ------------------------------------------------------------------ main loop
$port = $Port
$listener = $null
while (-not $listener) {
    try {
        $listener = [System.Net.Sockets.TcpListener]::new([System.Net.IPAddress]::Loopback, $port)
        $listener.Start()
    } catch {
        $port++
        $listener = $null
        if ($port -gt $Port + 20) { throw }
    }
}

$url = "http://127.0.0.1:$port/"
Write-Host '========================================================' -ForegroundColor DarkGray
Write-Host '  RVT -> GLB 离线转换器已启动' -ForegroundColor Cyan
Write-Host "  地址：$url" -ForegroundColor White
Write-Host '  关闭本窗口即停止服务' -ForegroundColor DarkGray
Write-Host '========================================================' -ForegroundColor DarkGray

if ($Open) { Start-Process $url }

while ($true) {
    try {
        $client = $listener.AcceptTcpClient()
    } catch {
        Log ("ACCEPT FAILED " + $_.Exception.Message)
        Start-Sleep -Milliseconds 200
        continue
    }
    $client.NoDelay = $true
    try {
        $stream = $client.GetStream()
        $stream.ReadTimeout = 3600000
        $headers = Read-Headers $stream
        $firstLine = ($headers -split "`r`n")[0]
        if (-not $firstLine) { continue }
        $parts = $firstLine.Split(' ')
        $method = $parts[0]
        $rawPath = if ($parts.Length -gt 1) { $parts[1] } else { '/' }
        $pq = Get-Query $rawPath
        Log "$method $rawPath"

        switch -Regex ($pq.path) {
            '^/$|^/index\.html$' {
                $html = Get-Content -LiteralPath (Join-Path $Web 'index.html') -Raw -Encoding UTF8
                $bytes = [System.Text.Encoding]::UTF8.GetBytes($html)
                Write-Response $stream '200 OK' 'text/html; charset=utf-8' $bytes
            }
            '^/convert$|^/convert\.html$' {
                $html = Get-Content -LiteralPath (Join-Path $Web 'convert.html') -Raw -Encoding UTF8
                $bytes = [System.Text.Encoding]::UTF8.GetBytes($html)
                Write-Response $stream '200 OK' 'text/html; charset=utf-8' $bytes
            }
            '^/preview$' {
                Write-Response $stream '302 Found' 'text/plain' ([byte[]]@()) 'Location: /preview/'
            }
            '^/preview/' {
                Handle-Preview $stream $pq.path.Substring('/preview/'.Length)
            }
            '^/health$' {
                Send-Json $stream @{ ok = $true; exe = (Test-Path -LiteralPath $Exe); repair = $false; preview = (Test-Path -LiteralPath (Join-Path $Preview 'index.html')); optimize = $false; presets = @() }
            }
            '^/repair$' {
                Send-Json $stream @{ ok = $false; error = 'FBX 修补需要 Python 版服务（当前是 PowerShell 兜底），安装 Python 后重启即可' } '501 Not Implemented'
            }
            '^/convert$' {
                if ($method -eq 'POST') { Handle-Convert $stream $headers $pq.query }
                else { Send-Json $stream @{ ok = $false; error = 'POST only' } '405 Method Not Allowed' }
            }
            '^/download$' { Handle-Download $stream $pq.query $client }
            '^/chunk$' { Handle-Chunk $stream $pq.query }
            default {
                Send-Json $stream @{ ok = $false; error = 'not found' } '404 Not Found'
            }
        }
    } catch {
        Log ("ERROR " + $_.Exception.Message + " @ " + $_.InvocationInfo.ScriptLineNumber)
        Write-Host "[警告] 请求处理失败：$($_.Exception.Message)" -ForegroundColor Yellow
    } finally {
        try { $client.Close() } catch { }
    }
}




