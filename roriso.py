#!/usr/bin/env python3
import os
import sys
import shutil
import subprocess
import tempfile
from pathlib import Path

SCRIPT_DIR = Path(__file__).parent.resolve()
DEFAULT_OUT_DIR = SCRIPT_DIR / "out"
ROOTFS_BASE_DIR = SCRIPT_DIR / "rootfs"
ISO_LABEL = "RORKOS_LIVE"
ARCH = "x86_64"
GROUP = "dinit-bash-busybox-limine-doas-eudev-linux_xanmod-glibc-base.yaml"
DEFAULT_WORKSPACE = os.environ.get("ROR_WORKSPACE", "/var/ror/cache")

def is_root():
    return os.geteuid() == 0

def die(msg):
    print(f"[ERROR] {msg}", file=sys.stderr)
    sys.exit(1)

def run(cmd, **kwargs):
    cmd_str = [str(a) for a in cmd]
    print(f"[RUN] {' '.join(cmd_str)}")
    subprocess.run(cmd_str, check=True, **kwargs)

def find_rorcut():
    candidates = [
        SCRIPT_DIR.parent / "rorcut" / "rorcut.py",
        SCRIPT_DIR / "rorcut.py",
    ]
    which = shutil.which("rorcut")
    if which:
        candidates.append(Path(which).resolve())
    for c in candidates:
        if c.exists() and c.is_file():
            return c
    die(f"rorcut not found. Searched in: {[str(c) for c in candidates]}")

def find_syslinux_dir():
    candidates = [
        SCRIPT_DIR / "syslinux",
        Path("/usr/lib/syslinux/bios"),
        Path("/usr/share/syslinux/bios"),
        Path("/usr/lib/syslinux"),
        Path("/usr/share/syslinux"),
        Path("/usr/lib/ISOLINUX"),
    ]
    for c in candidates:
        if (c / "isolinux.bin").exists():
            return c
    return None

def find_limine_dir():
    candidates = [
        Path("/usr/share/limine"),
        Path("/usr/local/share/limine"),
    ]
    for c in candidates:
        if (c / "limine-bios.sys").exists():
            return c
    return None

def check_tools(bootloader="syslinux"):
    required = ["ror", "mksquashfs", "xorriso"]
    if bootloader == "limine":
        required.append("limine")
        if not find_limine_dir():
            die("limine boot files not found in /usr/share/limine or /usr/local/share/limine")
    elif bootloader == "syslinux":
        required.extend(["grub-mkstandalone", "mkfs.fat", "mcopy", "mmd"])
        if not find_syslinux_dir():
            die("syslinux BIOS files (isolinux.bin) not found")

    missing = [t for t in required if not shutil.which(t)]
    if missing:
        die(f"Missing tools: {', '.join(missing)}")
    if not find_rorcut():
        die("rorcut not found")
    if not is_root():
        print("[WARN] Not running as root — some operations may fail if elevated privileges are required", file=sys.stderr)

def build_rootfs(target_dir: Path, workspace: str, group: str = GROUP,
                 init_system: str = None, rebuild: bool = False):
    if target_dir.exists() and any(target_dir.iterdir()):
        if rebuild:
            print(f"[INFO] --rebuild-rootfs specified, safely unmounting and removing existing rootfs at {target_dir}...")
            subprocess.run(["sudo", "umount", "-R", str(target_dir)], stderr=subprocess.DEVNULL)
            if is_root():
                shutil.rmtree(target_dir, ignore_errors=True)
            else:
                subprocess.run(["sudo", "rm", "-rf", str(target_dir)], check=True)
            target_dir.mkdir(parents=True, exist_ok=True)
        else:
            print(f"[SKIP] Rootfs already exists at {target_dir}")
            return

    src = SCRIPT_DIR / "base.yaml"
    groups_dir = Path("/var/ror/packages/groups")
    groups_dir.mkdir(parents=True, exist_ok=True)
    if src.exists() and group == "base" and init_system is None:
        shutil.copy2(str(src), groups_dir / "base.yaml")

    actual_group = group
    group_path_candidate = Path(group)
    if not group_path_candidate.is_file():
        if (SCRIPT_DIR / group).is_file():
            group_path_candidate = SCRIPT_DIR / group
        elif (SCRIPT_DIR / "groups" / group).is_file():
            group_path_candidate = SCRIPT_DIR / "groups" / group
        elif (SCRIPT_DIR / "groups" / f"{group}.yaml").is_file():
            group_path_candidate = SCRIPT_DIR / "groups" / f"{group}.yaml"

    if group_path_candidate.is_file():
        dest_in_groups = groups_dir / group_path_candidate.name
        try:
            shutil.copy2(str(group_path_candidate), str(dest_in_groups))
        except Exception:
            pass
        actual_group = str(group_path_candidate.resolve())

    if init_system:
        base_group_file = groups_dir / "base.yaml"
        if not base_group_file.exists() and src.exists():
            shutil.copy2(str(src), base_group_file)
        import yaml
        with open(base_group_file, "r", encoding="utf-8") as f:
            grp_data = yaml.safe_load(f)
        KNOWN_INITS = ("dinit", "openrc", "systemd", "sinit", "s6")
        pkgs = [p for p in grp_data.get("packages", []) if p not in KNOWN_INITS]
        pkgs.append(init_system)
        grp_data["packages"] = pkgs
        actual_group = f"base_{init_system}"
        grp_data["name"] = actual_group
        custom_group_file = groups_dir / f"{actual_group}.yaml"
        with open(custom_group_file, "w", encoding="utf-8") as f:
            yaml.dump(grp_data, f)

    env = os.environ.copy()
    env["ROR_WORKSPACE"] = workspace
    run(["ror", "build-rootfs", "--group", actual_group,
         "--target", str(target_dir), "--arch", ARCH], env=env)
    if not target_dir.is_dir():
        die("Rootfs not created")
    for item in target_dir.iterdir():
        if item.is_dir() and "-pkg-" in item.name:
            shutil.rmtree(item, ignore_errors=True)


def make_squashfs(target_dir: Path, out_dir: Path) -> Path:
    for item in target_dir.iterdir():
        if item.is_dir() and "-pkg-" in item.name:
            shutil.rmtree(item, ignore_errors=True)
    output = out_dir / f"{target_dir.name}.squashfs"
    out_dir.mkdir(parents=True, exist_ok=True)
    if output.exists():
        output.unlink()

    import multiprocessing
    total_cpus = multiprocessing.cpu_count()
    max_procs = max(1, total_cpus // 2)

    pseudo_file = out_dir / "squashfs_pseudo.txt"
    potential_pseudos = [
        ("home/rorkos", "m 755 1000 1000"),
        ("usr/bin/doas", "m 4755 0 0"),
        ("usr/libexec/dbus-daemon-launch-helper", "m 4750 0 100"),
        ("usr/lib64/libexec/dbus-daemon-launch-helper", "m 4750 0 100"),
        ("usr/lib/polkit-1/polkit-agent-helper-1", "m 4755 0 0"),
        ("usr/lib64/polkit-1/polkit-agent-helper-1", "m 4755 0 0"),
        ("usr/libexec/sddm-helper", "m 755 0 0"),
        ("usr/lib/sddm/sddm-helper", "m 755 0 0"),
        ("usr/libexec/sddm-helper-start-wayland", "m 755 0 0"),
        ("usr/lib/sddm/sddm-helper-start-wayland", "m 755 0 0"),
        ("var/lib/sddm", "m 1777 64 64"),
    ]
    pseudo_lines = [
        f"{rel_path} {spec}"
        for rel_path, spec in potential_pseudos
        if (target_dir / rel_path).exists()
    ]
    pseudo_file.write_text("\n".join(pseudo_lines) + "\n", encoding="utf-8")

    common_args = [
        "mksquashfs", str(target_dir), str(output),
        "-all-root",
        "-pseudo-override",
        "-pf", str(pseudo_file),
        "-processors", str(max_procs),
        "-noappend",
        "-e", "dev", "proc", "sys"
    ]

    print(f"[INFO] squashfs: fast compression (zstd level 1, {max_procs} threads)")
    run(common_args + ["-comp", "zstd", "-Xcompression-level", "1"])
    return output


def _kernel_version_key(v: str):
    import re
    return [int(text) if text.isdigit() else text.lower()
            for text in re.split(r'([0-9]+)', str(v))]

def find_kernel_version(target_dir: Path) -> str:
    md = target_dir / "lib/modules"
    if not md.is_dir():
        die("No /lib/modules in rootfs")
    versions = sorted((d.name for d in md.iterdir() if d.is_dir()), key=_kernel_version_key)
    if not versions:
        die("No kernel modules found in rootfs")
    return versions[-1]

def find_kernel_binary(target_dir: Path) -> Path:
    boot = target_dir / "boot"
    if not boot.exists():
        die("No /boot in rootfs")
    candidates = sorted(boot.glob("vmlinuz-*"), key=lambda p: _kernel_version_key(p.name))
    if not candidates:
        die("No vmlinuz found in rootfs /boot")
    return candidates[-1]

def build_initramfs(target_dir: Path, out_dir: Path, kernel_ver: str) -> Path:
    output = out_dir / "initramfs.img"
    if output.exists():
        output.unlink()
    rorcut = find_rorcut()
    udev_backend = "eudev" if (target_dir / "usr/bin/udevd").exists() or (target_dir / "sbin/udevd").exists() else "mdev"
    cmd = [sys.executable, str(rorcut),
           "--target", "live", "--host-utils",
           "--udev", udev_backend,
           "-r", str(target_dir), "-v", "-f",
           str(output), kernel_ver,
           "--add-drivers",
           "ata_piix", "cdrom", "sr_mod", "isofs", "squashfs", "overlay", "loop", "dm-mod",
           "vfat", "fat", "exfat", "ntfs3", "ext4", "nls_cp437", "nls_iso8859-1",
           "ahci", "nvme", "virtio_blk", "virtio_pci",
           "virtio_scsi", "sd_mod", "xhci_hcd", "ehci_hcd",
           "usb_storage", "uas",
           "rfkill", "cfg80211", "mac80211",
           "e1000e", "r8169", "igc", "alx", "tg3", "virtio-gpu"]
    run(cmd)
    return output

def make_limine_cfg(label: str) -> str:
    kp = (f"root=LABEL={label} rorcut.sqfile=rootfs.squashfs "
          f"console=tty0 loglevel=7")
    return f"""timeout: 1

/RorkOS Live
    protocol: linux
    kernel_path: boot():/vmlinuz
    cmdline: {kp}
    module_path: boot():/initramfs.img

/RorkOS Live (Copy to RAM)
    protocol: linux
    kernel_path: boot():/vmlinuz
    cmdline: {kp} rorcut.toram
    module_path: boot():/initramfs.img

/RorkOS Live (verbose)
    protocol: linux
    kernel_path: boot():/vmlinuz
    cmdline: {kp} loglevel=8 ignore_loglevel
    module_path: boot():/initramfs.img

/RorkOS Live (nomodeset)
    protocol: linux
    kernel_path: boot():/vmlinuz
    cmdline: {kp} nomodeset
    module_path: boot():/initramfs.img
"""

def build_iso(kernel_binary: Path, initramfs: Path, squashfs: Path,
              output_iso: Path, bootloader: str = "syslinux") -> Path:
    with tempfile.TemporaryDirectory(prefix="roriso_") as tmpdir:
        work = Path(tmpdir)
        iso = work / "iso_root"
        iso.mkdir()

        shutil.copy2(kernel_binary, iso / "vmlinuz")
        shutil.copy2(initramfs, iso / "initramfs.img")
        shutil.copy2(squashfs, iso / "rootfs.squashfs")
        (iso / "boot").mkdir(parents=True, exist_ok=True)
        (iso / "boot" / "rorkos.uuid").write_text(ISO_LABEL + "\n")
        (iso / "rorkos.uuid").write_text(ISO_LABEL + "\n")

        kp = (f"root=LABEL={ISO_LABEL} rorcut.sqfile=rootfs.squashfs "
              f"edd=off console=ttyS0,115200 console=tty0 loglevel=7")

        if bootloader == "limine":
            limine_dir = find_limine_dir()
            if not limine_dir:
                die("limine directory not found")
            for f in ["limine-bios.sys", "limine-bios-cd.bin", "limine-uefi-cd.bin"]:
                src_f = limine_dir / f
                if src_f.exists():
                    shutil.copy2(src_f, iso / f)
            cfg_content = make_limine_cfg(ISO_LABEL)
            (iso / "limine.cfg").write_text(cfg_content)
            (iso / "limine.conf").write_text(cfg_content)
            (iso / "boot/limine").mkdir(parents=True, exist_ok=True)
            (iso / "boot/limine/limine.conf").write_text(cfg_content)
            (iso / "boot/limine/limine.cfg").write_text(cfg_content)

            xorriso = ["xorriso", "-as", "mkisofs", "-iso-level", "3",
                       "-full-iso9660-filenames", "-joliet", "-rational-rock",
                       "-volid", ISO_LABEL, "-appid", "RorkOS Live",
                       "-b", "limine-bios-cd.bin",
                       "-no-emul-boot", "-boot-load-size", "4", "-boot-info-table",
                       "--efi-boot", "limine-uefi-cd.bin",
                       "-efi-boot-part", "--efi-boot-image", "--protective-msdos-label",
                       "-output", str(output_iso), str(iso)]
            run(xorriso)
            run(["limine", "bios-install", str(output_iso)])
        else:
            (iso / "boot").mkdir(exist_ok=True)
            (iso / "boot" / "rorkos.uuid").touch()

            bios = iso / "boot/syslinux"
            bios.mkdir(parents=True, exist_ok=True)
            iso_isolinux = iso / "isolinux"
            iso_isolinux.mkdir(parents=True, exist_ok=True)
            sp = find_syslinux_dir()
            if not sp:
                die("syslinux directory not found")
            mod_dirs = [
                sp,
                Path("/usr/lib/syslinux/modules/bios"),
                Path("/usr/lib/syslinux/bios"),
                Path("/usr/share/syslinux/bios"),
            ]
            for mod in ["menu.c32", "libutil.c32", "reboot.c32", "poweroff.c32", "ldlinux.c32"]:
                for md in mod_dirs:
                    src = md / mod
                    if src.exists():
                        shutil.copy2(src, bios / mod)
                        shutil.copy2(src, iso_isolinux / mod)
                        break

            cfg_text = f"""DEFAULT rorkos
PROMPT 0 TIMEOUT 10 UI menu.c32
MENU TITLE RorkOS Live
LABEL rorkos
    MENU LABEL RorkOS Live
    LINUX /vmlinuz
    INITRD /initramfs.img
    APPEND {kp}
LABEL rorkos-toram
    MENU LABEL RorkOS Live (Copy to RAM)
    LINUX /vmlinuz
    INITRD /initramfs.img
    APPEND {kp} rorcut.toram
LABEL rorkos-verbose
    MENU LABEL RorkOS Live (verbose)
    LINUX /vmlinuz
    INITRD /initramfs.img
    APPEND {kp} loglevel=8
LABEL rorkos-nomodeset
    MENU LABEL RorkOS Live (nomodeset)
    LINUX /vmlinuz
    INITRD /initramfs.img
    APPEND {kp} nomodeset
LABEL reboot COM32 reboot.c32
LABEL poweroff COM32 poweroff.c32
"""
            (bios / "syslinux.cfg").write_text(cfg_text)
            (bios / "isolinux.cfg").write_text(cfg_text)
            (iso_isolinux / "syslinux.cfg").write_text(cfg_text)
            (iso_isolinux / "isolinux.cfg").write_text(cfg_text)

            bio = bios / "isolinux.bin"
            hdp = bios / "isohdpfx.bin"
            if (sp / "isolinux.bin").exists():
                shutil.copy2(sp / "isolinux.bin", bio)
                shutil.copy2(sp / "isolinux.bin", iso_isolinux / "isolinux.bin")
            if (sp / "isohdpfx.bin").exists():
                shutil.copy2(sp / "isohdpfx.bin", hdp)
                shutil.copy2(sp / "isohdpfx.bin", iso_isolinux / "isohdpfx.bin")

            embed = work / "embed.cfg"
            embed.write_text(f'search --no-floppy --set=root --file /boot/rorkos.uuid\n'
                             f'configfile ($root)/boot/grub/grub.cfg\n')
            gt = {"x86_64": "x86_64-efi", "i686": "i386-efi", "aarch64": "arm64-efi"}.get(ARCH, f"{ARCH}-efi")
            gb = work / f"BOOT{ARCH.upper()}.EFI"
            run(["grub-mkstandalone", "--format", gt, "--modules",
                 "all_video boot cat configfile echo ext2 fat font gfxterm gzio "
                 "iso9660 linux loopback ls minicmd normal part_gpt part_msdos "
                 "probe reboot search search_fs_file search_fs_uuid search_label "
                 "sleep squash4 test video",
                 "--locales", "", "--themes", "",
                 f"--output={gb}", f"boot/grub/grub.cfg={embed}"])

            ue = {"x86_64": "x64", "i686": "IA32", "aarch64": "AA64"}.get(ARCH, "X64")
            efi = work / "efiboot.img"
            with open(efi, "wb") as f:
                f.truncate(16 * 1024 * 1024)
            run(["mkfs.fat", "-F16", "-s", "1", "-I", "-n", "RORISO_EFI", str(efi)])
            run(["mmd", "-i", str(efi), "::/EFI", "::/EFI/BOOT"])
            run(["mcopy", "-i", str(efi), str(gb), f"::/EFI/BOOT/BOOT{ue}.EFI"])
            shutil.copy2(efi, iso / "efiboot.img")

            grub = iso / "boot/grub"
            grub.mkdir(parents=True, exist_ok=True)
            (grub / "grub.cfg").write_text(
                f'set timeout=5\n'
                f'menuentry "RorkOS Live" {{ linux /vmlinuz {kp} ; initrd /initramfs.img }}\n'
                f'menuentry "RorkOS Live (verbose)" {{ linux /vmlinuz {kp} loglevel=8 ; initrd /initramfs.img }}\n'
                f'menuentry "RorkOS Live (nomodeset)" {{ linux /vmlinuz {kp} nomodeset ; initrd /initramfs.img }}\n'
                f'menuentry "Reboot" {{ reboot }}\n'
                f'menuentry "Poweroff" {{ halt }}\n')

            xorriso = ["xorriso", "-as", "mkisofs", "-iso-level", "3",
                       "-full-iso9660-filenames", "-joliet", "-rational-rock",
                       "-volid", ISO_LABEL, "-appid", "RorkOS Live",
                       "-eltorito-boot", "boot/syslinux/isolinux.bin",
                       "-eltorito-catalog", "boot/syslinux/boot.cat",
                       "-no-emul-boot", "-boot-load-size", "4", "-boot-info-table"]
            if hdp.exists():
                xorriso.extend(["-isohybrid-mbr", str(hdp)])
            xorriso.extend(["-eltorito-alt-boot", "-e", "efiboot.img", "-no-emul-boot",
                            "-isohybrid-gpt-basdat",
                            "-output", str(output_iso), str(iso)])
            run(xorriso)

    print(f"\n[OK] ISO successfully created: {output_iso}")
    return output_iso

def main():
    import argparse
    ap = argparse.ArgumentParser(description="Build RorkOS live ISO")
    ap.add_argument("--bootloader", choices=["syslinux", "limine"], default="syslinux",
                    help="Bootloader to use (default: syslinux)")
    ap.add_argument("--target-dir", type=Path, default=None,
                    help="Target rootfs directory (default: ./rootfs/rootfs_<group>)")
    ap.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR,
                    help=f"Output artifacts directory (default: {DEFAULT_OUT_DIR})")
    ap.add_argument("--output", type=Path, default=None,
                    help="Output ISO path (default: ./iso/<group>.iso)")
    ap.add_argument("--workspace", type=str, default=DEFAULT_WORKSPACE,
                    help="ROR workspace path")
    ap.add_argument("--init", type=str, choices=["dinit", "openrc", "systemd", "sinit", "s6"], default=None,
                    help="Init system to install (dinit, openrc, systemd, sinit, s6)")
    ap.add_argument("--group", type=str, default=GROUP,
                    help=f"Package group to install (default: {GROUP})")
    ap.add_argument("--rebuild-rootfs", action="store_true",
                    help="Rebuild rootfs from scratch even if target directory exists")
    args = ap.parse_args()

    raw_group = str(args.group).strip()
    if raw_group.endswith(".yaml"):
        group_base = Path(raw_group[:-5]).name
    elif raw_group.endswith(".yml"):
        group_base = Path(raw_group[:-4]).name
    else:
        group_base = Path(raw_group).stem

    if args.target_dir is None:
        target_dir = ROOTFS_BASE_DIR / f"rootfs_{group_base}"
    else:
        target_dir = args.target_dir
    target_dir.parent.mkdir(parents=True, exist_ok=True)

    if args.output is None:
        out_iso = SCRIPT_DIR / "iso" / f"{group_base}.iso"
    else:
        out_iso = args.output
    out_iso.parent.mkdir(parents=True, exist_ok=True)

    check_tools(bootloader=args.bootloader)
    build_rootfs(target_dir, args.workspace, group=args.group,
                 init_system=args.init, rebuild=args.rebuild_rootfs)
    kv = find_kernel_version(target_dir)
    kb = find_kernel_binary(target_dir)
    i = build_initramfs(target_dir, args.out_dir, kv)
    sq = make_squashfs(target_dir, args.out_dir)
    build_iso(kb, i, sq, output_iso=out_iso, bootloader=args.bootloader)





if __name__ == "__main__":
    main()
