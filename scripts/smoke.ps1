# End-to-end smoke test against a running instance (Windows PowerShell 5.1 or PowerShell 7).
# Usage: $env:BASE_URL='http://localhost:8080'; .\scripts\smoke.ps1
# Leaves nothing behind except two throwaway players; the quiz is deleted at the end.
$ErrorActionPreference = 'Stop'
$base = if ($env:BASE_URL) { $env:BASE_URL } else { 'http://localhost:8080' }
$base = "$base/api"
$script:n = 0
function Ok($m) { $script:n++; Write-Host "[$script:n] ok   $m" }
function Die($m) { Write-Host "[$($script:n + 1)] FAIL $m" -ForegroundColor Red; exit 1 }
function Call($method, $path, $headers = @{}, $body = $null) {
  try {
    $a = @{ Method = $method; Uri = "$base$path"; Headers = $headers; UseBasicParsing = $true }
    if ($null -ne $body) { $a.Body = ($body | ConvertTo-Json -Compress); $a.ContentType = 'application/json' }
    Invoke-RestMethod @a
  } catch { Die "$method ${path}: $($_.Exception.Message)" }
}
function Rnd($len) { -join (1..$len | ForEach-Object { [char](97 + (Get-Random -Maximum 26)) }) }

$h = Call GET '/health'
if ($h.status -ne 'ok') { Die 'health is not ok' }
Ok "health: $($h.ai_mode) mode"

$s = Rnd 8; $p1 = "smoke_$s"; $p2 = "smokeb_$s"
$k1 = (Call POST '/players' @{} @{ username = $p1 }).player_key
$k2 = (Call POST '/players' @{} @{ username = $p2 }).player_key
if (-not $k1 -or -not $k2) { Die 'no player_key' }
Ok "created players $p1 (uploader) and $p2 (player)"

# A short real document (the AI refuses gibberish), plus a unique line: the library refuses duplicate documents.
$text = "Smoke test run $s.`n" + @'
The water cycle moves water between the oceans, the air and the land.
Evaporation happens when sunlight warms the ocean and turns liquid water into vapour.
Condensation happens when that vapour cools high in the sky and forms clouds of tiny droplets.
Precipitation falls from the clouds as rain, snow, sleet or hail.
Rivers carry rainwater downhill until it reaches a lake or the sea.
Some rainwater soaks into the soil and becomes groundwater stored in rock layers called aquifers.
Plants pull water from the soil through their roots and release vapour through their leaves, a process called transpiration.
Glaciers store fresh water as ice for hundreds or even thousands of years.
About ninety-seven percent of the water on Earth is salty seawater.
Most of the remaining fresh water is frozen in ice sheets at the poles.
The sun provides the energy that drives the whole water cycle.
'@ + "`n"
# Build the multipart body by hand so it also works on Windows PowerShell 5.1 (no -Form there).
$bd = [guid]::NewGuid().ToString('N'); $crlf = "`r`n"
$mp = "--$bd${crlf}Content-Disposition: form-data; name=`"username`"$crlf$crlf$p1$crlf" +
      "--$bd${crlf}Content-Disposition: form-data; name=`"file`"; filename=`"smoke_$s.txt`"${crlf}Content-Type: text/plain$crlf$crlf$text$crlf--$bd--$crlf"
try {
  $up = Invoke-RestMethod -Method POST -Uri "$base/quizzes" -Headers @{ 'X-Player-Key' = $k1 } `
    -ContentType "multipart/form-data; boundary=$bd" -Body ([Text.Encoding]::UTF8.GetBytes($mp)) -UseBasicParsing
} catch { Die "POST /quizzes: $($_.Exception.Message)" }
$qid = $up.id; $ek = $up.edit_key
if (-not $qid -or -not $ek) { Die 'upload gave no id/edit_key' }
Ok "uploaded document as quiz $qid"

for ($i = 0; ; $i++) {
  $q = Call GET "/quizzes/$qid"
  if ($q.status -eq 'ready') { break }
  if ($q.status -eq 'failed') { Die "quiz failed: $($q.failure_code)" }
  if ($i -ge 90) { Die "quiz still $($q.status) after 90 s" }
  Start-Sleep -Seconds 1
}
Ok 'quiz ready'

$at = Call POST "/quizzes/$qid/attempts" @{ 'X-Player-Key' = $k2 } @{ username = $p2; quizmaster_id = 'deadpan' }
$aid = $at.attempt_id; $th = @{ 'X-Attempt-Token' = $at.attempt_token }
$nq = @($at.questions).Count
if ($nq -lt 5) { Die "expected at least 5 questions, got $nq" }
if (($at | ConvertTo-Json -Depth 8) -match 'correct_index|source_quote') { Die 'attempt start leaked the answer' }
Ok "$p2 started attempt $aid with $nq questions"

$hint = Call POST "/attempts/$aid/questions/$($at.questions[0].id)/hint" $th
Ok "hint used (hints remaining: $($hint.hints_remaining))"

foreach ($qn in $at.questions) { $null = Call POST "/attempts/$aid/answers" $th @{ question_id = $qn.id; selected_index = 0 } }
Ok "answered all $nq questions"

$f = Call POST "/attempts/$aid/finish" $th
if ($f.total -ne $nq) { Die "finish total is $($f.total), not $nq" }
if ($f.hints_used -ne 1) { Die 'finish does not show 1 hint used' }
Ok "finished: $($f.correct)/$($f.total) correct"

$lb = Call GET "/quizzes/$qid/leaderboard"
if (-not ($lb.entries | Where-Object { $_.username -eq $p2 })) { Die "$p2 missing from the quiz leaderboard" }
Ok "$p2 is on the quiz leaderboard"

$null = Call DELETE "/quizzes/$qid" @{ 'X-Edit-Key' = $ek }
$gone = $false
try { Invoke-RestMethod -Method GET -Uri "$base/quizzes/$qid" -UseBasicParsing | Out-Null }
catch { if ($_.Exception.Response -and [int]$_.Exception.Response.StatusCode -eq 404) { $gone = $true } }
if (-not $gone) { Die 'quiz still exists after delete' }
Ok 'quiz deleted with the edit key'
Write-Host "Smoke test passed ($script:n steps)."
