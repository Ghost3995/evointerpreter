# v3.59: Hy-MT3-7B vs 1.8B on a PC with the app installed (another Windows PC), using the installed app's own files.
# Generated from tools/hymt7b_soak.tpl.ps1 (FLORES-200 devtest English sentences, CC BY-SA 4.0, embedded).
# Runs llama-server with the same arguments the app uses (-c 4096 -np 2 -ngl 99 -t 4), sends sentences at meeting pace
# (half-sentence preview + whole-sentence final, one final every PaceS seconds), records latency, errors, VRAM and memory.
# Never closes the user's programs; refuses to run when free VRAM is too small. Writes only to OutDir.
param(
    [double]$Minutes18 = 10,
    [double]$Minutes7B = 60,
    [double]$PaceS = 3.6,
    [string]$OutDir = (Join-Path $PSScriptRoot "tlt_7b_soak"),
    [string]$Model7B = ""
)
$ErrorActionPreference = "Stop"
New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
$om = Join-Path $env:LOCALAPPDATA "TeamsLiveTranslator\offline_models"
$exe = Join-Path $om "hymt3\cuda\llama-server.exe"
$m18 = Join-Path $om "hymt3\Hy-MT3-1.8B-Q4_K_M.gguf"
$m7 = if ($Model7B) { $Model7B } else { Join-Path $om "hymt3_7b\Hy-MT3-7B-Q4_K_M.gguf" }
foreach ($p in @($exe, $m18, $m7)) { if (-not (Test-Path $p)) { throw "missing: $p" } }
$appDir = $null
$tp = Get-Process -Name TeamsLiveTranslator -ErrorAction SilentlyContinue | Select-Object -First 1
if ($tp -and $tp.Path) { $appDir = Split-Path $tp.Path }
foreach ($c in @((Join-Path $env:ProgramFiles "TeamsLiveTranslator"), (Join-Path $env:LOCALAPPDATA "Programs\TeamsLiveTranslator"))) {
    if (-not $appDir -and (Test-Path (Join-Path $c "_internal\cublas64_12.dll"))) { $appDir = $c }
}
if (-not $appDir) { throw "installed app folder (with _internal\cublas64_12.dll) not found" }
$cublas = Join-Path $appDir "_internal"
$sentences = '__SENTENCES_JSON__' | ConvertFrom-Json

function Get-Vram {
    $l = (& nvidia-smi --query-gpu=memory.used,memory.total --format=csv,noheader,nounits | Select-Object -First 1) -split ","
    return @{ used = [int]$l[0].Trim(); total = [int]$l[1].Trim() }
}

function Invoke-Phase([string]$name, [string]$model, [double]$minutes) {
    $v0 = Get-Vram
    $need = if ($name -eq "7b") { 6800 } else { 2400 }
    if (($v0.total - $v0.used) -lt $need) {
        return [ordered]@{ phase = $name; skipped = "free VRAM $($v0.total - $v0.used) MiB < $need MiB (other programs are using the card; nothing was closed)" }
    }
    $port = Get-Random -Minimum 20000 -Maximum 40000
    $key = [guid]::NewGuid().ToString("N")
    $log = Join-Path $OutDir "server_$name.log"
    $psi = New-Object System.Diagnostics.ProcessStartInfo
    $psi.FileName = $exe
    $psi.Arguments = "-m `"$model`" --host 127.0.0.1 --port $port --api-key $key -c 4096 -np 2 -ngl 99 -t 4 -tb 4 --no-webui --jinja"
    $psi.UseShellExecute = $false
    $psi.CreateNoWindow = $true
    $psi.RedirectStandardOutput = $true
    $psi.RedirectStandardError = $true
    $psi.WorkingDirectory = Split-Path $exe
    $psi.EnvironmentVariables["PATH"] = "$(Split-Path $exe);$cublas;$($env:PATH)"
    $proc = [System.Diagnostics.Process]::Start($psi)
    $outTask = $proc.StandardOutput.ReadToEndAsync()
    $errTask = $proc.StandardError.ReadToEndAsync()
    $hdr = @{ Authorization = "Bearer $key" }
    $t0 = Get-Date
    $ready = $false
    while (((Get-Date) - $t0).TotalSeconds -lt 180 -and -not $proc.HasExited) {
        try { $h = Invoke-RestMethod -Uri "http://127.0.0.1:$port/health" -Headers $hdr -TimeoutSec 2; if ($h.status -eq "ok") { $ready = $true; break } } catch { }
        Start-Sleep -Milliseconds 500   # waiting for this script's own server to load (measurement tool only)
    }
    $loadS = [math]::Round(((Get-Date) - $t0).TotalSeconds, 1)
    if (-not $ready) {
        if (-not $proc.HasExited) { $proc.Kill() }
        return [ordered]@{ phase = $name; failed = "server not ready after $loadS s" }
    }
    $lat = New-Object System.Collections.Generic.List[double]
    $plat = New-Object System.Collections.Generic.List[double]
    $samples = New-Object System.Collections.Generic.List[object]
    $errors = 0; $slow = 0; $i = 0
    $start = Get-Date
    $nextSample = $start
    $prompt = "将以下文本翻译为繁体中文，注意只需要输出翻译后的结果，不要额外解释：`n`n"
    while (((Get-Date) - $start).TotalMinutes -lt $minutes) {
        $s = $sentences[$i % $sentences.Count]; $i++
        $due = (Get-Date).AddSeconds($PaceS)
        $w = $s -split " "
        foreach ($kind in @("preview", "final")) {
            $text = if ($kind -eq "preview") { ($w[0..([math]::Max(0, [int]($w.Count / 2) - 1))] -join " ") } else { $s }
            $mt = [math]::Max(48, [math]::Min(600, 40 + [int]($text.Length * 1.6)))
            $body = @{ messages = @(@{ role = "user"; content = $prompt + $text }); max_tokens = $mt; temperature = 0.7; top_p = 0.6; top_k = 20; repeat_penalty = 1.05; seed = 42; stream = $false } | ConvertTo-Json -Depth 5 -Compress
            $sw = [System.Diagnostics.Stopwatch]::StartNew()
            try {
                $null = Invoke-RestMethod -Uri "http://127.0.0.1:$port/v1/chat/completions" -Method Post -Headers $hdr -ContentType "application/json; charset=utf-8" -Body ([Text.Encoding]::UTF8.GetBytes($body)) -TimeoutSec 30
                $sec = $sw.Elapsed.TotalSeconds
                if ($kind -eq "final") { $lat.Add($sec); if ($sec -gt 3) { $slow++ } } else { $plat.Add($sec) }
            } catch { $errors++ }
        }
        if ((Get-Date) -ge $nextSample) {
            $v = Get-Vram
            $p = Get-Process -Id $proc.Id -ErrorAction SilentlyContinue
            $samples.Add([ordered]@{ t_s = [int]((Get-Date) - $start).TotalSeconds; vram_used_mib = $v.used; server_priv_mb = if ($p) { [int]($p.PrivateMemorySize64 / 1MB) } else { -1 }; finals = $lat.Count; errors = $errors })
            $nextSample = (Get-Date).AddSeconds(30)
        }
        if ($proc.HasExited) { break }
        $rest = ($due - (Get-Date)).TotalMilliseconds
        if ($rest -gt 0) { Start-Sleep -Milliseconds ([int]$rest) }   # meeting pace
    }
    $alive = -not $proc.HasExited
    if ($alive) { $proc.Kill(); $proc.WaitForExit(5000) | Out-Null }
    try { ($outTask.Result + $errTask.Result) | Out-File -Encoding utf8 $log } catch { }
    $sorted = @($lat | Sort-Object)
    $psorted = @($plat | Sort-Object)
    function Q($a, $q) { if ($a.Count -eq 0) { return $null }; return [math]::Round($a[[math]::Min($a.Count - 1, [int]($a.Count * $q))], 3) }
    return [ordered]@{
        phase = $name; load_s = $loadS; minutes = $minutes; finals = $lat.Count; previews = $plat.Count; errors = $errors
        final_median_s = (Q $sorted 0.5); final_p90_s = (Q $sorted 0.9); final_max_s = (Q $sorted 0.999); finals_over_3s = $slow
        preview_median_s = (Q $psorted 0.5); server_alive_at_end = $alive; vram_before_mib = $v0.used
        vram_peak_mib = ($samples | ForEach-Object { $_.vram_used_mib } | Measure-Object -Maximum).Maximum
        server_priv_first_mb = if ($samples.Count) { $samples[0].server_priv_mb } else { $null }
        server_priv_last_mb = if ($samples.Count) { $samples[$samples.Count - 1].server_priv_mb } else { $null }
        samples = $samples
    }
}

$gpu = (& nvidia-smi --query-gpu=name,driver_version --format=csv,noheader | Select-Object -First 1)
$res = [ordered]@{ gpu = $gpu; app_running = [bool]$tp; started = (Get-Date).ToString("s") }
$res["p18"] = Invoke-Phase "1.8b" $m18 $Minutes18
$res["p7b"] = Invoke-Phase "7b" $m7 $Minutes7B
$res["finished"] = (Get-Date).ToString("s")
$json = $res | ConvertTo-Json -Depth 6
$json | Out-File -Encoding utf8 (Join-Path $OutDir "result.json")
foreach ($k in @("p18", "p7b")) { $r = $res[$k]; $r.Remove("samples"); Write-Output ("RESULT_$k " + ($r | ConvertTo-Json -Compress)) }
