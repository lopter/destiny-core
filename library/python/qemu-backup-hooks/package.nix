{
  buildPythonApplication,
  click,
  pytest,
  setuptools,
}:
buildPythonApplication {
  pname = "qemu-backup-hooks";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [
    setuptools
  ];

  dependencies = [
    click
  ];

  nativeCheckInputs = [
    pytest
  ];
}
