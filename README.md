# roriso

Live ISO image generator for RorkOS.

## Description

roriso builds bootable live ISO images from package recipes using ror, rorcut, and a selected bootloader (limine or syslinux).

## Dependencies

- python3
- ror
- rorcut
- mksquashfs
- xorriso
- limine (for limine bootloader)
- syslinux, grub-mkstandalone, mtools, dosfstools (for syslinux bootloader)

## Usage

```sh
python3 roriso.py [options]
```

### Options

- `--bootloader {limine,syslinux}`: Bootloader to install (default: syslinux).
- `--group <file.yaml>`: Package group recipe (default: dinit-bash-busybox-limine-doas-eudev-linux_xanmod-glibc-base.yaml).
- `--target-dir <path>`: Directory for rootfs (default: ./rootfs/rootfs_<group>).
- `--out-dir <path>`: Directory for artifacts (default: ./out).
- `--output <path>`: Output ISO path (default: ./iso/<group>.iso).
- `--workspace <path>`: ROR cache directory (default: /var/ror/cache).
- `--init {dinit,openrc,systemd,sinit,s6}`: Init system override.
- `--rebuild-rootfs`: Rebuild rootfs from scratch if directory exists.

### Examples

Build with limine:
```sh
python3 roriso.py --bootloader limine
```

Build specific recipe:
```sh
python3 roriso.py --bootloader limine --group custom-profile.yaml
```
