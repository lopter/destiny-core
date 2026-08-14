{
  buildPythonPackage,
  setuptools,
  ofxstatement,
}:
buildPythonPackage {
  pname = "ofxstatement-common";
  version = "0.0.1";

  src = ./.;

  pyproject = true;

  build-system = [ setuptools ];

  dependencies = [ ofxstatement ];
}
