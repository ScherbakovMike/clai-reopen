<#
.SYNOPSIS
  Create an Ubuntu 24.04 desktop VM in Hyper-V for the clai-reopen Linux end-to-end test.

.DESCRIPTION
  - downloads the Ubuntu 24.04 cloud image and converts it to VHDX with qemu-img
  - builds a cloud-init seed ISO: user "tester" with an SSH key and a password, tmux, python3-tk,
    pipx, ubuntu-desktop-minimal, Hyper-V KVP daemon, GDM autologin on Xorg (so the login
    autostart can be checked after a reboot without anyone typing a password)
  - creates a Gen2 VM (secure boot with the UEFI CA template) on the "Default Switch" and starts it
  - waits for SSH and prints how to connect

  Needs Windows PowerShell 5.1 (the Hyper-V module) and membership in "Hyper-V Administrators"
  (or an elevated prompt). Run from the repo root:
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File tests\e2e\hyperv\New-TestVM.ps1
  Artefacts (disk, ISO, SSH key, password) go to tests\e2e\hyperv\out (git-ignored).
#>
param(
  [string]$Name = "claude-reopen-vm",
  [int]$MemoryGB = 6,
  [int]$Cpus = 4,
  [int]$DiskGB = 40,
  [string]$Switch = "Default Switch",
  [string]$ImageUrl = "https://cloud-images.ubuntu.com/noble/current/noble-server-cloudimg-amd64.img",
  [int]$WaitMinutes = 40,
  [switch]$WaitOnly  # only wait for an already created VM to finish provisioning
)
$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path
$Out = Join-Path $Here "out"
New-Item -ItemType Directory -Force -Path $Out | Out-Null
# the disk and the seed ISO: outside a synced or backed-up folder (OneDrive, Google Drive), which would read the
# disk file again each time the VM writes to it
$VmDir = if ($env:CLAI_VM_DIR) { Join-Path $env:CLAI_VM_DIR $Name } else { $Out }
New-Item -ItemType Directory -Force -Path $VmDir | Out-Null
$Key = Join-Path $Out "id_ed25519"
$PwFile = Join-Path $Out "tester-password.txt"

function Get-VmIp {
  $ips = @((Get-VMNetworkAdapter -VMName $Name).IPAddresses | Where-Object { $_ -match '^\d+\.\d+\.\d+\.\d+$' })
  if ($ips.Count) { return $ips[0] }
  try { return (Resolve-DnsName "$Name.mshome.net" -Type A -ErrorAction Stop | Select-Object -First 1).IPAddress } catch { return $null }
}

function Wait-VmReady {
  # ssh writes "connection refused" to stderr while the VM boots: don't let that abort the script.
  $ErrorActionPreference = "Continue"
  $deadline = (Get-Date).AddMinutes($WaitMinutes)
  $ready = $false
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Seconds 20
    $ip = Get-VmIp
    if (-not $ip) { continue }
    $r = cmd /c "ssh -i `"$Key`" -o StrictHostKeyChecking=no -o UserKnownHostsFile=NUL -o ConnectTimeout=5 -o BatchMode=yes -o LogLevel=QUIET tester@$ip `"test -f /var/lib/cloud/instance/clai-reopen-ready && cloud-init status | grep -q done && systemctl is-active gdm`" 2>nul"
    if ($r -eq "active") { $ready = $true; break }
  }
  $ip = Get-VmIp
  @{ name = $Name; ip = $ip; key = $Key; user = "tester" } | ConvertTo-Json | Set-Content (Join-Path $Out "vm.json")
  if (-not $ready) { Write-Warning "VM not ready after $WaitMinutes min (ip: $ip). Check the console: vmconnect localhost $Name"; exit 1 }
  Write-Host "READY  ssh -i `"$Key`" tester@$ip   (console password in $PwFile)"
  exit 0
}

if ($WaitOnly) { Wait-VmReady }
if (Get-VM -Name $Name -ErrorAction SilentlyContinue) { throw "VM '$Name' already exists. Remove it first (Remove-VM -Name $Name -Force), pass -Name, or use -WaitOnly." }

# 1. SSH key + console password ------------------------------------------------------------------
if (-not (Test-Path $Key)) {
  cmd /c "ssh-keygen -q -t ed25519 -N `"`" -C clai-reopen-test -f `"$Key`"" | Out-Null
}
$PubKey = (Get-Content "$Key.pub" -Raw).Trim()
if (-not (Test-Path $PwFile)) {
  $chars = "abcdefghijkmnpqrstuvwxyzABCDEFGHJKLMNPQRSTUVWXYZ23456789"
  -join (1..14 | ForEach-Object { $chars[(Get-Random -Maximum $chars.Length)] }) | Set-Content -NoNewline $PwFile
}
$Password = (Get-Content $PwFile -Raw).Trim()

# 2. Disk ------------------------------------------------------------------------------------------
$Img = Join-Path $Out "noble-server-cloudimg-amd64.img"
if (-not (Test-Path $Img)) {
  Write-Host "Downloading $ImageUrl ..."
  curl.exe -fL --retry 3 -o "$Img.part" $ImageUrl
  if ($LASTEXITCODE -ne 0) { throw "download failed" }
  Move-Item "$Img.part" $Img
}
$Vhdx = Join-Path $VmDir "$Name.vhdx"
if (-not (Test-Path $Vhdx)) {
  $Sparse = "$Vhdx.sparse"
  & qemu-img convert -f qcow2 -O vhdx -o subformat=dynamic $Img $Sparse
  if ($LASTEXITCODE -ne 0) { throw "qemu-img convert failed" }
  # qemu-img on Windows creates NTFS *sparse* files, which Hyper-V refuses to attach:
  # stream-copy into a normal file, then grow it with Hyper-V's own tooling.
  $in = [IO.File]::OpenRead($Sparse)
  $outFs = [IO.File]::Create($Vhdx)
  try { $in.CopyTo($outFs, 8MB) } finally { $outFs.Close(); $in.Close() }
  Remove-Item $Sparse
  Resize-VHD -Path $Vhdx -SizeBytes ([int64]$DiskGB * 1GB)
}

# 3. cloud-init seed -------------------------------------------------------------------------------
$Seed = Join-Path $Out "seed"
New-Item -ItemType Directory -Force -Path $Seed | Out-Null
$UserData = @"
#cloud-config
hostname: $Name
users:
  - name: tester
    gecos: clai-reopen tester
    groups: [sudo]
    shell: /bin/bash
    sudo: ALL=(ALL) NOPASSWD:ALL
    lock_passwd: false
    plain_text_passwd: '$Password'
    ssh_authorized_keys:
      - $PubKey
ssh_pwauth: false
package_update: true
packages:
  - tmux
  - python3-tk
  - python3-venv
  - pipx
  - git
  - jq
  - imagemagick
  - xdotool
  - linux-cloud-tools-virtual
  - ubuntu-desktop-minimal
write_files:
  - path: /etc/gdm3/custom.conf
    content: |
      [daemon]
      AutomaticLoginEnable=true
      AutomaticLogin=tester
      WaylandEnable=false
runcmd:
  - systemctl set-default graphical.target
  - [sh, -c, "systemctl enable --now hv-kvp-daemon.service || true"]
  # the desktop's NetworkManager runs the network; networkd's wait-online would wait 2 minutes at every boot
  - [sh, -c, "systemctl mask systemd-networkd-wait-online.service || true"]
  - [sh, -c, "su - tester -c 'curl -fsSL https://claude.ai/install.sh | bash' > /var/log/claude-install.log 2>&1 || true"]
  - [sh, -c, "su - tester -c 'gsettings set org.gnome.desktop.session idle-delay 0' || true"]
  - touch /var/lib/cloud/instance/clai-reopen-ready
power_state:
  mode: reboot
  message: rebooting into the desktop
  condition: true
"@
$MetaData = "instance-id: $Name-$(Get-Date -Format yyyyMMddHHmmss)`nlocal-hostname: $Name`n"
$NetCfg = "version: 2`nethernets:`n  primary:`n    match: {name: `"e*`"}`n    dhcp4: true`n"
[IO.File]::WriteAllText((Join-Path $Seed "user-data"), $UserData.Replace("`r`n", "`n"))
[IO.File]::WriteAllText((Join-Path $Seed "meta-data"), $MetaData)
[IO.File]::WriteAllText((Join-Path $Seed "network-config"), $NetCfg)
$Iso = Join-Path $VmDir "$Name-seed.iso"
& uv run --quiet --with pycdlib python (Join-Path $Here "make_seed.py") $Iso (Join-Path $Seed "user-data") (Join-Path $Seed "meta-data") (Join-Path $Seed "network-config")
if ($LASTEXITCODE -ne 0) { throw "seed ISO build failed" }

# 4. VM --------------------------------------------------------------------------------------------
$vm = New-VM -Name $Name -Generation 2 -MemoryStartupBytes ($MemoryGB * 1GB) -VHDPath $Vhdx -SwitchName $Switch
Set-VMMemory -VMName $Name -DynamicMemoryEnabled $false
Set-VMProcessor -VMName $Name -Count $Cpus
Set-VMFirmware -VMName $Name -EnableSecureBoot On -SecureBootTemplate MicrosoftUEFICertificateAuthority `
  -FirstBootDevice (Get-VMHardDiskDrive -VMName $Name)
Add-VMDvdDrive -VMName $Name -Path $Iso
Set-VM -Name $Name -AutomaticCheckpointsEnabled $false -CheckpointType Standard
Enable-VMIntegrationService -VMName $Name -Name "Guest Service Interface"
Start-VM -Name $Name
Write-Host "VM '$Name' started. Provisioning (desktop packages) takes 10-30 minutes..."

# 5. Wait for SSH (first boot) and the post-provisioning reboot -------------------------------------
Wait-VmReady
