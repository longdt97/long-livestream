# Long LiveStream - trình cài đặt cho Windows
# Cài cố định vào C:\Long LiveStream. Tự tải Python (qua uv) và ffmpeg, tự chạy nền khi bật máy.
# Có 2 cách chạy:
#   1) Bấm đúp CaiDat.bat  -> menu: trang điều khiển (+ trạm) / chỉ trang điều khiển / gỡ cài đặt
#   2) Lệnh một dòng do trang điều khiển tạo (irm ... | iex) -> cài trạm phát cho VPS
# Khi chạy theo cách 2, các biến $LL_Mode, $LL_Panel, $LL_AgentId, $LL_Token, $LL_PackageUrl được đặt sẵn ở đầu.

function Invoke-LongLiveStreamSetup {
    $ErrorActionPreference = 'Stop'
    $ProgressPreference = 'SilentlyContinue'
    try { [Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12 } catch {}
    try { [Console]::OutputEncoding = [Text.Encoding]::UTF8 } catch {}

    $Root = 'C:\Long LiveStream'
    $Port = 8800
    $TaskPanel = 'Long LiveStream Panel'
    $TaskAgent = 'Long LiveStream Tram'
    $Py = Join-Path $Root '.venv\Scripts\python.exe'
    $Mode = if (Get-Variable -Name LL_Mode -Scope Global -ErrorAction SilentlyContinue) { $Global:LL_Mode } else { '' }

    function Say([string]$m, [string]$c = 'Gray') { Write-Host $m -ForegroundColor $c }
    function Step([string]$m) { Write-Host ''; Write-Host ">> $m" -ForegroundColor Cyan }
    function Ask([string]$q) { return (Read-Host $q).Trim() }
    function Yes([string]$q) { $a = Ask "$q (c/k)"; return ($a -match '^(c|co|y|yes)$') }

    # ---------- quyền admin ----------
    $admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole(
        [Security.Principal.WindowsBuiltInRole]::Administrator)
    if (-not $admin) {
        Say 'Cần quyền Administrator. Hãy mở PowerShell bằng "Run as administrator" rồi dán lại lệnh.' 'Red'
        return
    }

    # ---------- các bước nhỏ ----------
    function Stop-LLTasks([bool]$agentOnly = $false) {
        # chế độ cài trạm: chỉ dừng trạm, không đụng tới trang điều khiển nếu máy này cũng có
        $tasks = if ($agentOnly) { @($TaskAgent) } else { @($TaskPanel, $TaskAgent) }
        foreach ($t in $tasks) {
            if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
                Stop-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
            }
        }
        # tắt python của Long LiveStream (KHÔNG tắt ffmpeg -> các luồng vẫn live, trạm mới sẽ nhận lại)
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
            Where-Object { $_.ExecutablePath -and $_.ExecutablePath -like "$Root\*" -and $_.Name -like 'python*' -and
                           ((-not $agentOnly) -or ($_.CommandLine -like '* agent *')) } |
            ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Start-Sleep -Seconds 2
    }

    function Get-SourceApp {
        if ($Global:LL_PackageUrl) {
            Step 'Tải bộ cài từ trang điều khiển'
            $tmp = Join-Path $env:TEMP ('longlive_' + [guid]::NewGuid().ToString('N'))
            New-Item -ItemType Directory -Path $tmp | Out-Null
            $zip = Join-Path $tmp 'goi.zip'
            Invoke-WebRequest -Uri $Global:LL_PackageUrl -OutFile $zip -UseBasicParsing
            Expand-Archive -Path $zip -DestinationPath $tmp -Force
            $init = Get-ChildItem -Path $tmp -Recurse -Filter '__init__.py' |
                Where-Object { $_.Directory.Name -eq 'long_livestream' } | Select-Object -First 1
            if (-not $init) { throw 'Gói cài đặt không đúng cấu trúc' }
            return $init.Directory.Parent.FullName
        }
        if ($PSScriptRoot) { return (Split-Path -Parent $PSScriptRoot) }
        throw 'Không tìm thấy mã nguồn để cài'
    }

    function Install-App([string]$src) {
        Step "Chép chương trình vào $Root"
        New-Item -ItemType Directory -Path $Root -Force | Out-Null
        $dst = Join-Path $Root 'app'
        if ((Resolve-Path -LiteralPath $src).Path.TrimEnd('\') -ne $dst.TrimEnd('\')) {
            if (Test-Path -LiteralPath $dst) { Remove-Item -LiteralPath $dst -Recurse -Force }
            Copy-Item -LiteralPath $src -Destination $dst -Recurse -Force
            Get-ChildItem $dst -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force
        }
        # để sẵn CaiDat.bat trong thư mục cài (dùng để cài lại / gỡ)
        $bat = "@echo off`r`ncd /d `"%~dp0`"`r`nnet session >nul 2>&1`r`nif errorlevel 1 (`r`n  powershell -NoProfile -Command `"Start-Process -FilePath '%~f0' -Verb RunAs`"`r`n  exit /b`r`n)`r`npowershell -NoProfile -ExecutionPolicy Bypass -File `"%~dp0app\scripts\caidat.ps1`"`r`npause`r`n"
        [IO.File]::WriteAllText((Join-Path $Root 'CaiDat.bat'), $bat, [Text.Encoding]::ASCII)
    }

    function Get-Zip([string[]]$urls, [string]$out) {
        foreach ($u in $urls) {
            try { Invoke-WebRequest -Uri $u -OutFile $out -UseBasicParsing; return } catch { Say "  Không tải được từ $u, thử nguồn khác..." 'DarkYellow' }
        }
        throw "Không tải được $out"
    }

    function Install-Python {
        $tools = Join-Path $Root 'tools'
        New-Item -ItemType Directory -Path $tools -Force | Out-Null
        $uv = Join-Path $tools 'uv.exe'
        if (-not (Test-Path $uv)) {
            Step 'Tải uv (công cụ cài Python)'
            $z = Join-Path $env:TEMP 'uv.zip'
            Get-Zip @('https://github.com/astral-sh/uv/releases/latest/download/uv-x86_64-pc-windows-msvc.zip') $z
            $x = Join-Path $env:TEMP ('uv_' + [guid]::NewGuid().ToString('N'))
            Expand-Archive -Path $z -DestinationPath $x -Force
            Copy-Item (Get-ChildItem $x -Recurse -Filter 'uv.exe' | Select-Object -First 1).FullName $uv
            Remove-Item $z, $x -Recurse -Force -ErrorAction SilentlyContinue
        }
        $env:UV_PYTHON_INSTALL_DIR = Join-Path $Root 'python'
        $env:UV_CACHE_DIR = Join-Path $Root 'cache_uv'
        if (-not (Test-Path $Py)) {
            Step 'Cài Python 3.12 (riêng cho Long LiveStream, không ảnh hưởng máy)'
            $venv = Join-Path $Root '.venv'
            if (Test-Path -LiteralPath $venv) { Remove-Item -LiteralPath $venv -Recurse -Force }
            & $uv venv --seed --python 3.12 $venv
            if ($LASTEXITCODE -ne 0) { throw 'Cài Python lỗi' }
        }
        Step 'Cài thư viện'
        & $uv pip install --python $Py -r (Join-Path $Root 'app\requirements.txt')
        if ($LASTEXITCODE -ne 0) { throw 'Cài thư viện lỗi' }
        Remove-Item (Join-Path $Root 'cache_uv') -Recurse -Force -ErrorAction SilentlyContinue
    }

    function Install-Ffmpeg {
        $tools = Join-Path $Root 'tools'
        if ((Test-Path (Join-Path $tools 'ffmpeg.exe')) -and (Test-Path (Join-Path $tools 'ffprobe.exe'))) { return }
        Step 'Tải ffmpeg (khoảng 100 MB, chờ chút)'
        $z = Join-Path $env:TEMP 'ffmpeg.zip'
        Get-Zip @('https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip',
                  'https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/ffmpeg-master-latest-win64-gpl.zip') $z
        $x = Join-Path $env:TEMP ('ff_' + [guid]::NewGuid().ToString('N'))
        Expand-Archive -Path $z -DestinationPath $x -Force
        foreach ($n in @('ffmpeg.exe', 'ffprobe.exe')) {
            Copy-Item (Get-ChildItem $x -Recurse -Filter $n | Select-Object -First 1).FullName (Join-Path $tools $n) -Force
        }
        Remove-Item $z, $x -Recurse -Force -ErrorAction SilentlyContinue
    }

    function Register-LLTask([string]$name, [string]$runArgs) {
        $action = New-ScheduledTaskAction -Execute $Py -Argument $runArgs -WorkingDirectory (Join-Path $Root 'app')
        $trigger = New-ScheduledTaskTrigger -AtStartup
        # không giới hạn thời gian chạy (mặc định Windows tự tắt sau 3 ngày!), tự chạy lại nếu bị dừng
        $settings = New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 999 `
            -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
            -StartWhenAvailable -MultipleInstances IgnoreNew
        $principal = New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
        Register-ScheduledTask -TaskName $name -Action $action -Trigger $trigger -Settings $settings `
            -Principal $principal -Force | Out-Null
        Start-ScheduledTask -TaskName $name
    }

    function Wait-Panel {
        for ($i = 0; $i -lt 90; $i++) {
            try { Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/me" -UseBasicParsing -TimeoutSec 3 | Out-Null; return $true } catch { Start-Sleep -Seconds 2 }
        }
        return $false
    }

    function Write-AgentConf([string]$panel, [string]$id, [string]$token) {
        $d = Join-Path $Root 'data_agent'
        New-Item -ItemType Directory -Path $d -Force | Out-Null
        $json = '{"panel": "' + $panel + '", "id": "' + $id + '", "token": "' + $token + '"}'
        [IO.File]::WriteAllText((Join-Path $d 'agent.json'), $json, (New-Object Text.UTF8Encoding($false)))
    }

    function Check-Port {
        while ($true) {
            $c = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
            if (-not $c) { return }
            $p = Get-CimInstance Win32_Process -Filter "ProcessId=$($c.OwningProcess)" -ErrorAction SilentlyContinue
            if ($p -and $p.ExecutablePath -and $p.ExecutablePath -like "$Root\*") { return }
            Say "Cổng $Port đang bị chương trình khác dùng (có thể là bản Long LiveStream cũ đang mở)." 'Yellow'
            Say 'Hãy đóng các cửa sổ chay_panel / chay_tram cũ, rồi bấm Enter để kiểm tra lại.' 'Yellow'
            Read-Host | Out-Null
        }
    }

    function Import-OldData {
        if ((Test-Path (Join-Path $Root 'data_panel')) -or (Test-Path (Join-Path $Root 'data_agent'))) { return }
        Say ''
        Say 'Nếu bạn đã từng cài bản cũ ở thư mục khác, kéo thả thư mục cũ đó vào đây rồi Enter' 'White'
        $old = (Ask '(bỏ trống rồi Enter nếu cài mới)').Trim('"')
        if (-not $old) { return }
        foreach ($d in @('data_panel', 'data_agent')) {
            $src = Join-Path $old $d
            if (Test-Path -LiteralPath $src) {
                Copy-Item -LiteralPath $src -Destination (Join-Path $Root $d) -Recurse -Force
                Say "  Đã chuyển $d" 'Green'
            }
        }
        # file đệm video nằm ở thư mục mới -> trạm sẽ phát lại các luồng một lần
        $rt = Join-Path $Root 'data_agent\streams.json'
        if (Test-Path $rt) { Say '  Lưu ý: các luồng đang live từ bản cũ sẽ được phát lại một lần (vài giây).' 'DarkYellow' }
    }

    function Open-Firewall {
        Remove-NetFirewallRule -DisplayName "Long LiveStream $Port" -ErrorAction SilentlyContinue
        New-NetFirewallRule -DisplayName "Long LiveStream $Port" -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow | Out-Null
        Say "  Đã mở cổng $Port trên tường lửa Windows" 'Green'
    }

    function Add-Shortcut {
        $url = Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'Long LiveStream.url'
        [IO.File]::WriteAllText($url, "[InternetShortcut]`r`nURL=http://localhost:$Port/`r`n", [Text.Encoding]::ASCII)
    }

    # ---------- các chế độ ----------
    function Do-InstallPanel([bool]$withAgent) {
        Check-Port
        $src = Get-SourceApp
        Stop-LLTasks
        Install-App $src
        Import-OldData
        Install-Python
        if ($withAgent) { Install-Ffmpeg }
        Step 'Cài trang điều khiển chạy nền (tự bật khi khởi động máy)'
        Register-LLTask $TaskPanel "`"$Root\app\run.py`" panel --port $Port --data `"$Root\data_panel`""
        if (-not (Wait-Panel)) { throw 'Trang điều khiển không khởi động được. Xem log: C:\Long LiveStream\data_panel\logs' }
        if ($withAgent) {
            Step 'Cài trạm phát cho chính máy này'
            if (-not (Test-Path (Join-Path $Root 'data_agent\agent.json'))) {
                Push-Location (Join-Path $Root 'app')
                $out = & $Py -m long_livestream add-local-agent --data "$Root\data_panel" --name $env:COMPUTERNAME
                Pop-Location
                $a = $out | Select-Object -Last 1 | ConvertFrom-Json
                Write-AgentConf "http://127.0.0.1:$Port" $a.id $a.token
            }
            Register-LLTask $TaskAgent "`"$Root\app\run.py`" agent --data `"$Root\data_agent`""
        } elseif (Get-ScheduledTask -TaskName $TaskAgent -ErrorAction SilentlyContinue) {
            Unregister-ScheduledTask -TaskName $TaskAgent -Confirm:$false
        }
        Say ''
        if (Yes 'Cho VPS khác kết nối tới trang điều khiển này? Chọn c nếu đây là VPS chính, k nếu chỉ thử trên máy cá nhân') { Open-Firewall }
        Add-Shortcut
        Say ''
        Say '==============================================' 'Green'
        Say ' Xong! Long LiveStream đã chạy nền.' 'Green'
        Say " Mở trang điều khiển: http://localhost:$Port  (biểu tượng 'Long LiveStream' trên màn hình)" 'Green'
        Say ' Lần đầu: tạo mật khẩu trên trang.' 'Green'
        Say '==============================================' 'Green'
        Start-Process "http://localhost:$Port/"
    }

    function Do-InstallAgent {
        if (-not $Global:LL_Panel -or -not $Global:LL_AgentId -or -not $Global:LL_Token) { throw 'Thiếu thông tin kết nối trạm' }
        $src = Get-SourceApp
        Stop-LLTasks $true
        Install-App $src
        Install-Python
        Install-Ffmpeg
        Write-AgentConf $Global:LL_Panel $Global:LL_AgentId $Global:LL_Token
        Step 'Cài trạm phát chạy nền (tự bật khi khởi động máy)'
        Register-LLTask $TaskAgent "`"$Root\app\run.py`" agent --data `"$Root\data_agent`""
        if (Get-ScheduledTask -TaskName $TaskPanel -ErrorAction SilentlyContinue) {
            # máy này cũng chạy trang điều khiển: khởi động lại để dùng cùng phiên bản code
            Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
                Where-Object { $_.ExecutablePath -and $_.ExecutablePath -like "$Root\*" -and $_.CommandLine -like '* panel *' } |
                ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
            Start-ScheduledTask -TaskName $TaskPanel -ErrorAction SilentlyContinue
        }
        Say ''
        Say '==============================================' 'Green'
        Say ' Xong! Trạm phát đã chạy nền và kết nối về trang điều khiển.' 'Green'
        Say ' Quay lại trang điều khiển: VPS này sẽ hiện chấm xanh sau vài giây.' 'Green'
        Say ' Nhớ tắt tự khởi động lại của Windows Update để luồng không bị rớt giữa đêm.' 'Yellow'
        Say '==============================================' 'Green'
    }

    function Do-Uninstall {
        if (-not (Yes 'Gỡ Long LiveStream khỏi máy này? Các luồng đang live trên máy này sẽ dừng')) { return }
        foreach ($t in @($TaskPanel, $TaskAgent)) {
            if (Get-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue) {
                Stop-ScheduledTask -TaskName $t -ErrorAction SilentlyContinue
                Unregister-ScheduledTask -TaskName $t -Confirm:$false
            }
        }
        Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
            Where-Object { $_.ExecutablePath -and $_.ExecutablePath -like "$Root\*" } |
            ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
        Remove-NetFirewallRule -DisplayName "Long LiveStream $Port" -ErrorAction SilentlyContinue
        Remove-Item (Join-Path ([Environment]::GetFolderPath('CommonDesktopDirectory')) 'Long LiveStream.url') -ErrorAction SilentlyContinue
        Start-Sleep -Seconds 2
        $keep = -not (Yes 'Xóa luôn dữ liệu (danh sách luồng, mật khẩu, video đã tải)?')
        Get-ChildItem $Root -Force | Where-Object { -not ($keep -and $_.Name -like 'data_*') -and $_.Name -ne 'CaiDat.bat' } |
            Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
        if (-not $keep) { Remove-Item $Root -Recurse -Force -ErrorAction SilentlyContinue }
        Say ('Đã gỡ.' + $(if ($keep) { " Dữ liệu vẫn giữ trong $Root (data_panel, data_agent)." } else { '' })) 'Green'
    }

    # ---------- chạy ----------
    try {
        if ($Mode -eq 'agent') { Do-InstallAgent; return }
        Say ''
        Say '   LONG LIVESTREAM - CÀI ĐẶT' 'Cyan'
        Say "   Thư mục cài: $Root" 'DarkGray'
        Say ''
        Say '   [1] Trang điều khiển + trạm phát trên máy này  (thử trên máy, hoặc VPS chính)'
        Say '   [2] Chỉ trang điều khiển'
        Say '   [3] Gỡ cài đặt'
        Say '   [0] Thoát'
        Say ''
        Say '   Muốn thêm VPS làm trạm phát: mở trang điều khiển -> "+ Thêm VPS" -> dán lệnh trên VPS đó.' 'DarkGray'
        Say ''
        switch (Ask 'Chọn') {
            '1' { Do-InstallPanel $true }
            '2' { Do-InstallPanel $false }
            '3' { Do-Uninstall }
            default { return }
        }
    } catch {
        Say ''
        Say ('LỖI: ' + $_.Exception.Message) 'Red'
        Say 'Chụp màn hình cửa sổ này gửi để được hỗ trợ.' 'Red'
    }
}

Invoke-LongLiveStreamSetup
