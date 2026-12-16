# _redact.ps1 - mask access tokens inside startup logs (same-length, in place).
#
# Why: the candidate/proctor launchers redirect DSH stdout to state/logs/*.log, and
# DSH prints "dsh web: http://127.0.0.1:PORT/?token=..." there. A same-Windows-account
# process could read that log and take over the other session's page. We cannot stop
# a same-account attacker, but we can stop the token from sitting in a log file.
#
# Byte-level, same-length masking: the child process keeps appending to the file, so
# truncating/rewriting would race with it. Replacing token chars with '*' in place
# keeps every offset stable.
function Redact-LogToken {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return $false }
    $fs = $null
    try {
        $fs = [System.IO.File]::Open($Path, [System.IO.FileMode]::Open, [System.IO.FileAccess]::ReadWrite, [System.IO.FileShare]::ReadWrite)
        $ms = New-Object System.IO.MemoryStream
        $fs.CopyTo($ms)
        $bytes = $ms.ToArray()
        $ms.Dispose()

        $marker = [System.Text.Encoding]::ASCII.GetBytes('token=')
        $isTokenChar = {
            param([byte]$b)
            # A-Z a-z 0-9 . _ ~ % -
            return (($b -ge 0x30 -and $b -le 0x39) -or ($b -ge 0x41 -and $b -le 0x5A) -or ($b -ge 0x61 -and $b -le 0x7A) -or $b -eq 0x2E -or $b -eq 0x5F -or $b -eq 0x7E -or $b -eq 0x25 -or $b -eq 0x2D)
        }
        $changed = $false
        $i = 0
        while ($i -le $bytes.Length - $marker.Length) {
            $hit = $true
            for ($j = 0; $j -lt $marker.Length; $j++) {
                if ($bytes[$i + $j] -ne $marker[$j]) { $hit = $false; break }
            }
            if (-not $hit) { $i++; continue }
            $k = $i + $marker.Length
            while ($k -lt $bytes.Length -and (& $isTokenChar $bytes[$k])) {
                if ($bytes[$k] -ne 0x2A) { $bytes[$k] = 0x2A; $changed = $true }
                $k++
            }
            $i = $k
        }

        # Mask provider-token shapes in place as well. Replacements stay the
        # same character/byte length so a child that keeps appending cannot be
        # disturbed by a shifting file offset.
        $utf8 = [System.Text.Encoding]::UTF8
        $text = $utf8.GetString($bytes)
        $originalText = $text
        $patterns = @(
            '(?i)(bearer\s+)(?<value>[A-Za-z0-9._~+/=-]{8,})',
            '(?i)(api[_-]?key["''\s:=]+)(?<value>[A-Za-z0-9._~+/=-]{8,})',
            '(?i)(authorization["''\s:=]+(?:bearer\s+)?)(?<value>[A-Za-z0-9._~+/=-]{8,})',
            '(?<value>sk-[A-Za-z0-9._-]{12,})',
            '(?<value>AIza[0-9A-Za-z_-]{35})',
            '(?<value>\b(?:AKIA|ASIA)[0-9A-Z]{16}\b)',
            '(?<value>\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b)'
        )
        foreach ($pattern in $patterns) {
            $evaluator = [System.Text.RegularExpressions.MatchEvaluator]{
                param($m)
                $prefix = $m.Groups[1].Value
                $value = $m.Groups['value'].Value
                return $prefix + ('*' * $value.Length)
            }
            $text = [regex]::Replace($text, $pattern, $evaluator)
        }
        if ($text -ne $originalText) {
            $maskedBytes = $utf8.GetBytes($text)
            if ($maskedBytes.Length -eq $bytes.Length) {
                $bytes = $maskedBytes
                $changed = $true
            }
        }
        if ($changed) {
            $fs.Position = 0
            $fs.Write($bytes, 0, $bytes.Length)
            $fs.Flush()
        }
        return $changed
    }
    catch {
        return $false
    }
    finally {
        if ($fs) { $fs.Dispose() }
    }
}

function Redact-Logs {
    param([string[]]$Paths)
    $masked = @()
    foreach ($p in $Paths) {
        if (Redact-LogToken $p) { $masked += (Split-Path -Leaf $p) }
    }
    return $masked
}

# Text form used before anything is printed or copied into evidence. This is a
# second line of defence; the Python redactor is used for archived files.
function Protect-Text {
    param([string]$Text)
    if ($null -eq $Text) { return '' }
    $text = $Text
    $text = [regex]::Replace($text, '(?i)(token=)[A-Za-z0-9._~%*+-]+', '$1***')
    $text = [regex]::Replace($text, '(?i)(bearer\s+)[A-Za-z0-9._~+/=-]+', '$1***')
    $text = [regex]::Replace($text, '(?i)(api[_-]?key["''\s:=]+)[A-Za-z0-9._~+/=-]{8,}', '$1***')
    $text = [regex]::Replace($text, '(?i)(authorization["''\s:=]+(?:bearer\s+)?)[A-Za-z0-9._~+/=-]{8,}', '$1***')
    $text = [regex]::Replace($text, 'sk-[A-Za-z0-9._-]{12,}', '***')
    $text = [regex]::Replace($text, 'AIza[0-9A-Za-z_-]{35}', '***')
    $text = [regex]::Replace($text, '\b(?:AKIA|ASIA)[0-9A-Z]{16}\b', '***')
    $text = [regex]::Replace($text, '\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b', '***')
    $text = [regex]::Replace($text, '-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP )?PRIVATE KEY-----', '[REDACTED:private_key]')
    return $text
}
