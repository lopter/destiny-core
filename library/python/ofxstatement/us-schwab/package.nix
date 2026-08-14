{
  buildPythonPackage,
  ofxstatement,
  ofxstatement-common,
  python-dateutil,
  setuptools,
}:
buildPythonPackage {
  pname = "ofxstatement-us-schwab";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [
    setuptools
  ];

  dependencies = [
    python-dateutil
    ofxstatement
    ofxstatement-common
  ];

  doCheck = false;
}
