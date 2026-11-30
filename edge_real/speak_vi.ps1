# Đọc câu thông báo bằng giọng tiếng Việt của Windows (Microsoft An, OneCore) — không cần cài thêm thư viện Python.
# Văn bản truyền qua biến môi trường ANNOUNCE_TEXT (không ghép vào lệnh, tránh lỗi ký tự đặc biệt).
# Nếu có ANNOUNCE_OUT thì ghi ra file .wav thay vì phát loa (dùng khi kiểm thử).
# Mã thoát: 0 = xong, 3 = máy chưa có giọng tiếng Việt, 4 = lỗi khác.
$ErrorActionPreference = 'Stop'
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    $null = [Windows.Media.SpeechSynthesis.SpeechSynthesizer, Windows.Media.SpeechSynthesis, ContentType = WindowsRuntime]
    $null = [Windows.Storage.Streams.DataReader, Windows.Storage.Streams, ContentType = WindowsRuntime]
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    function Wait-Op($op, [Type]$type) {
        $task = $asTask.MakeGenericMethod($type).Invoke($null, @($op))
        $null = $task.Wait(-1)
        return $task.Result
    }
    $voice = [Windows.Media.SpeechSynthesis.SpeechSynthesizer]::AllVoices | Where-Object { $_.Language -eq 'vi-VN' } | Select-Object -First 1
    if (-not $voice) { exit 3 }
    $synth = New-Object Windows.Media.SpeechSynthesis.SpeechSynthesizer
    $synth.Voice = $voice
    if ($env:ANNOUNCE_SSML -eq '1') {
        # SSML: cho phép đọc to / chậm riêng một phần câu (phần xếp loại).
        $operation = $synth.SynthesizeSsmlToStreamAsync($env:ANNOUNCE_TEXT)
    } else {
        $operation = $synth.SynthesizeTextToStreamAsync($env:ANNOUNCE_TEXT)
    }
    $stream = Wait-Op $operation ([Windows.Media.SpeechSynthesis.SpeechSynthesisStream])
    $size = [uint32]$stream.Size
    $reader = New-Object Windows.Storage.Streams.DataReader($stream.GetInputStreamAt(0))
    $null = Wait-Op ($reader.LoadAsync($size)) ([uint32])
    $bytes = New-Object byte[] $size
    $reader.ReadBytes($bytes)
    if ($env:ANNOUNCE_OUT) { [System.IO.File]::WriteAllBytes($env:ANNOUNCE_OUT, $bytes); exit 0 }
    $player = New-Object System.Media.SoundPlayer (New-Object System.IO.MemoryStream (, $bytes))
    $player.PlaySync()
    exit 0
} catch {
    [Console]::Error.WriteLine($_.Exception.Message)
    exit 4
}
