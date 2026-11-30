# SPDX-FileCopyrightText: 2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  bashNonInteractive,
  coreutils,
  fetchFromGitHub,
  gnugrep,
  gnupg,
  gnused,
  lib,
  makeWrapper,
  stdenvNoCC,
}:
stdenvNoCC.mkDerivation {
  pname = "yubitouch";
  version = "2021-02-22";

  src = fetchFromGitHub {
    owner = "a-dma";
    repo = "yubitouch";
    rev = "e813090dd4524190470382f5af0621e839388594";
    hash = "sha256-unNx8zt7CrGkFOxcONnwdQ1DbSv53L5nh1yWpniCVww=";
  };

  nativeBuildInputs = [ makeWrapper ];

  # For patchShebangs.
  buildInputs = [ bashNonInteractive ];

  dontConfigure = true;
  dontBuild = true;

  installPhase = ''
    runHook preInstall

    install -D --mode=0755 yubitouch.sh $out/bin/yubitouch
    install -D --mode=0644 --target-directory=$out/share/doc/yubitouch README.org

    runHook postInstall
  '';

  # gnupg is a suffix so that a gpg-connect-agent already in PATH, which
  # matches the running gpg-agent, has priority. pinentry is optional and
  # comes from PATH.
  postFixup = ''
    wrapProgram $out/bin/yubitouch \
      --prefix PATH : ${
        lib.makeBinPath [
          coreutils
          gnugrep
          gnused
        ]
      } \
      --suffix PATH : ${lib.makeBinPath [ gnupg ]}
  '';

  meta = {
    description = "Read, set or clear the touch requirements of the OpenPGP application on a YubiKey 4 or 5";
    homepage = "https://github.com/a-dma/yubitouch";
    license = lib.licenses.bsd2;
    mainProgram = "yubitouch";
    platforms = lib.platforms.unix;
  };
}
