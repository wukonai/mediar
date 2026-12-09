# 卸载 mediar 运行时（运行时安装包装的）。默认留下登录、设置和记录，只删程序：
#   powershell -ExecutionPolicy Bypass -File mediar-uninstall.ps1 [-Purge]
# -Purge 把整个 MEDIAR_HOME 删掉（登录、租约、设置、记录都没了）。工作区（默认 ~\Mediar）里的作品不动。
param([switch]$Purge)
$ErrorActionPreference = 'Stop'
function Send-EnvChange {
  # 通知已经开着的程序（资源管理器等）环境变量变了，新开的终端就能用 mediar
  if (-not ('MediarEnv' -as [type])) {
    Add-Type -Namespace '' -Name MediarEnv -MemberDefinition @'
[DllImport("user32.dll", SetLastError = true, CharSet = CharSet.Auto)]
public static extern IntPtr SendMessageTimeout(IntPtr hWnd, uint Msg, UIntPtr wParam, string lParam, uint fuFlags, uint uTimeout, out UIntPtr lpdwResult);
'@
  }
  $r = [UIntPtr]::Zero
  [void][MediarEnv]::SendMessageTimeout([IntPtr]0xffff, 0x1A, [UIntPtr]::Zero, 'Environment', 2, 3000, [ref]$r)
}

function Get-UserPathParts {
  $key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment')
  $raw = if ($key) { $key.GetValue('Path', '', 'DoNotExpandEnvironmentNames') } else { '' }
  return @(($raw -split ';') | Where-Object { $_ })
}

function Set-UserPathParts($parts) {
  # 按原样写回（保留 %USERPROFILE% 这种没展开的写法，类型是 REG_EXPAND_SZ）
  $key = [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment')
  $key.SetValue('Path', ($parts -join ';'), [Microsoft.Win32.RegistryValueKind]::ExpandString)
  $key.Close()
}

$home_ = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '..')).Path
if (-not (Test-Path -LiteralPath (Join-Path $home_ 'install.json'))) { Write-Error "$home_ 不像运行时安装包装的（没有 install.json），不动它"; exit 2 }
$bin = Join-Path $home_ 'bin'
$parts = Get-UserPathParts
if ($parts -contains $bin) {
  Set-UserPathParts @($parts | Where-Object { $_ -ne $bin })
  Write-Host "已从当前用户的 PATH 去掉 $bin"
}
$key = [Microsoft.Win32.Registry]::CurrentUser.OpenSubKey('Environment', $true)
if ($key -and $key.GetValue('MEDIAR_HOME') -eq $home_) { $key.DeleteValue('MEDIAR_HOME') }
Send-EnvChange
if ($Purge) {
  Remove-Item -LiteralPath $home_ -Recurse -Force
  Write-Host "已删除 $home_"
} else {
  foreach ($p in @('runtime', 'extensions', 'install.json', 'bin')) {
    $t = Join-Path $home_ $p
    if (Test-Path -LiteralPath $t) { Remove-Item -LiteralPath $t -Recurse -Force }
  }
  Write-Host "已删除 mediar 程序（runtime、extensions、bin）；登录和设置还在 $home_，彻底删加 -Purge"
}
exit 0
