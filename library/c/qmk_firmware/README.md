<!--
SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>

SPDX-License-Identifier: GPL-3.0-only
-->

# QMK Firmware — ZSA Ergodox EZ (STM32)

These instructions are for the ZSA Ergodox EZ purchased in 2025, which
uses an STM32F303 MCU and a DFU bootloader (USB ID `3297:2002`). They
do **not** apply to the Ergodox Infinity or older ATmega32U4-based
Ergodox EZ boards.

The keymap source lives in this repository under
`keyboards/zsa/ergodox_ez/keymaps/lopter_us_qwerty/` and must be
symlinked into ZSA's QMK firmware fork to build.

## Prerequisites

- A Debian distrobox container (or any Debian-based environment);
- On the host (NixOS): `dfu-util` (available via `nix-shell -p dfu-util`).

## Setup (one-time)

### 1. Create and enter the distrobox container

```sh
distrobox create \
    --image debian:stable \
    --name ergodox-debian \
    --yes \
    --hostname ergodox-debian \
    -ap "aptitude gcc-arm-none-eabi make git" \
    --home ~/vms/ergodox-debian
distrobox enter ergodox-debian
```

### 2. Clone ZSA's QMK firmware fork

From within the container (`~/vms/ergodox-debian` is the container's
home directory):

```sh
git clone https://github.com/zsa/qmk_firmware ~/zsa_qmk_firmware
cd ~/zsa_qmk_firmware
git submodule update --init --recursive
```

### 3. Symlink the keymap

From the ZSA QMK firmware checkout:

```sh
ln -s /path/to/destiny-core/library/c/qmk_firmware/keyboards/zsa/ergodox_ez/keymaps/lopter_us_qwerty \
    ~/zsa_qmk_firmware/keyboards/zsa/ergodox_ez/keymaps/lopter_us_qwerty
```

## Building

From within the distrobox container, in the ZSA QMK firmware checkout:

```sh
make zsa/ergodox_ez/stm32/base:lopter_us_qwerty
```

The firmware binary is produced at
`.build/zsa_ergodox_ez_stm32_base_lopter_us_qwerty.bin`.

## Flashing

Flashing is done from the NixOS host (not from inside the container),
because it needs direct USB device access.

1. Put the keyboard into DFU bootloader mode (press the reset button on
   the back of the left half, or use the `QK_BOOT` keycode if your
   keymap has one);
2. Verify the keyboard is in bootloader mode:

```sh
lsusb -d 3297:2002
# Expected: "ZSA Technology Labs Ergodox EZ Standard Bootloader"
```

3. Flash:

```sh
sudo dfu-util -a 0 -d 3297:2002 -s 0x08002000:leave -D .build/zsa_ergodox_ez_stm32_base_lopter_us_qwerty.bin
```

The `-s 0x08002000:leave` writes firmware at the correct offset (the
first 8 KiB is reserved for the DFU bootloader) and reboots the
keyboard into the new firmware after flashing.

## Troubleshooting

- `dfu-util -l` should list the device when it is in bootloader mode.
  If it doesn't, check USB permissions or try with `sudo`;
- The keyboard boots back into DFU mode after flashing: the firmware
  binary is likely built for the wrong MCU (e.g., ATmega32U4 from
  upstream QMK instead of STM32 from ZSA's fork);
- `wally-cli` from ZSA does not detect this keyboard model — use
  `dfu-util` instead.
