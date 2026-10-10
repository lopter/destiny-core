# SPDX-FileCopyrightText: 2024-2026 Louis Opter <louis@opter.org>
#
# SPDX-License-Identifier: GPL-3.0-only

{
  lib,
  buildPythonPackage,
  certbot,
  fetchFromGitHub,
  hvac,
  pyopenssl,
  setuptools,
  setuptools-scm,
  zope-component,
  zope-event,
  zope-interface,
}:
buildPythonPackage {
  pname = "certbot-vault";
  version = "0.3.8";
  pyproject = true;

  # update this can you load it from local disk
  # so you don't have to push/pull from github?
  src = fetchFromGitHub {
    owner = "lopter";
    repo = "certbot-vault-plugin";
    rev = "v0.3.8-lo-patches";
    sha256 = "sha256-LwXzk3ZkGYIs+UUETnwXNCza5g3sLaRA+B4XSON93mg=";
  };

  build-system = [
    setuptools
    setuptools-scm
  ];

  dependencies = [
    certbot
    hvac
    pyopenssl
    zope-component
    zope-event
    zope-interface
  ];

  meta = with lib; {
    homepage = "https://github.com/lopter/certbot-vault-plugin";
    description = "Plugin for Certbot to store certificates in HashiCorp Vault";
    licenses = licenses.mit;
    maintainers = [ ];
  };
}
