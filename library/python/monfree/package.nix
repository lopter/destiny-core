{
  buildPythonApplication,
  setuptools,
  click,
  prometheus-client,
  mtr,
  ...
}:
buildPythonApplication {
  pname = "monfree";
  meta.mainProgram = "monfree";
  src = ./.;
  version = "1.0.0";
  doCheck = false;
  pyproject = true;

  build-system = [
    setuptools
  ];

  dependencies = [
    click
    prometheus-client
  ];

  propagatedBuildInputs = [
    mtr
  ];
}
