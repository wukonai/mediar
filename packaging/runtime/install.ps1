# mediar 运行时离线安装（Windows，开发文档 R-8 形态 2）。在解开的安装包目录里运行：
#   powershell -ExecutionPolicy Bypass -File install.ps1 [-InstallHome <目录>] [-NoPath]
# 装到 MEDIAR_HOME（默认 %USERPROFILE%\.mediar）：自带的 Python、mediar 自己的代码，和包里带的其他组件；
# 写 <MEDIAR_HOME>\bin\mediar.cmd；不加 -NoPath 时把它加进当前用户的 PATH。不要管理员权限，不写系统目录。
# 卸载：<MEDIAR_HOME>\bin\mediar-uninstall.ps1
param(
  [string]$InstallHome = $(if ($env:MEDIAR_HOME) { $env:MEDIAR_HOME } else { Join-Path $env:USERPROFILE '.mediar' }),
  [switch]$NoPath
)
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

$here = $PSScriptRoot
$info = Get-Content -Raw -Encoding UTF8 (Join-Path $here 'bundle.json') | ConvertFrom-Json
$boot = Join-Path (Join-Path $here 'components') $info.boot_archive
if (-not (Test-Path -LiteralPath $boot)) { Write-Error "安装包不完整：缺 components\$($info.boot_archive)"; exit 2 }
New-Item -ItemType Directory -Force -Path $InstallHome | Out-Null
$InstallHome = (Resolve-Path -LiteralPath $InstallHome).Path
$tmp = Join-Path ([IO.Path]::GetTempPath()) ('mediar-install-' + [guid]::NewGuid().ToString('N'))
New-Item -ItemType Directory -Force -Path $tmp | Out-Null
Write-Host '正在准备安装…'
try {
  # 不用 Expand-Archive：机器上装了 PowerShell 7 时，Windows PowerShell 可能加载到它那份 Archive 模块而报错
  Add-Type -AssemblyName System.IO.Compression.FileSystem
  [System.IO.Compression.ZipFile]::ExtractToDirectory($boot, $tmp)
  & (Join-Path $tmp $info.boot_python) -X utf8 -I (Join-Path $here 'bootstrap.py') --bundle $here --home $InstallHome
  if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} finally {
  Remove-Item -LiteralPath $tmp -Recurse -Force -ErrorAction SilentlyContinue
}
$bin = Join-Path $InstallHome 'bin'
$default = Join-Path $env:USERPROFILE '.mediar'
$changed = $false
if (-not $NoPath) {
  $parts = Get-UserPathParts
  if ($parts -notcontains $bin) {
    Set-UserPathParts ($parts + $bin)
    $changed = $true
    Write-Host "已把 $bin 加进当前用户的 PATH（新开的终端生效）"
  }
}
if ($InstallHome -ne $default) {
  # 装在别处时记下 MEDIAR_HOME，编辑器的 MCP 配置、mediar 命令都按它找
  [Microsoft.Win32.Registry]::CurrentUser.CreateSubKey('Environment').SetValue('MEDIAR_HOME', $InstallHome)
  $changed = $true
}
if ($changed) { Send-EnvChange }
& (Join-Path $bin 'mediar.cmd') doctor *> $null
if ($LASTEXITCODE -eq 0) { Write-Host '体检通过：运行 mediar doctor 看详情' } else { Write-Host "装好了，但体检有提醒：运行 $bin\mediar.cmd doctor 看详情" }
exit 0
