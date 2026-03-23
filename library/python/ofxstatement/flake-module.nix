{
  perSystem =
    { pkgs, ... }:
    let
      systemPkgs = {
        buildPlatformPkgs = pkgs;
        inherit (pkgs) python3Packages;
      };

      mkOFXStatement = import ../../../third_party/pypi/ofxstatement.nix;
      ofxstatement = mkOFXStatement systemPkgs;

      ofxstatement-common = pkgs.python3Packages.buildPythonPackage {
        pname = "ofxstatement-common";
        src = ./common;
        version = "0.0.1";
        pyproject = true;

        build-system = [ pkgs.python3Packages.setuptools ];

        dependencies = [ ofxstatement ];
      };

      ofxstatement-us-schwab = pkgs.python3Packages.buildPythonPackage {
        pname = "ofxstatement-us-schwab";
        src = ./us-schwab;
        version = "0.0.1";
        pyproject = true;

        build-system = [ pkgs.python3Packages.setuptools ];

        dependencies = [
          pkgs.python3Packages.python-dateutil
          ofxstatement
          ofxstatement-common
        ];
        doCheck = false;
      };
    in
    {
      packages.ofxstatement-us-schwab = ofxstatement-us-schwab;

      devShells.ofxstatement = pkgs.mkShell {
        buildInputs = [
          ofxstatement-us-schwab
          pkgs.python3Packages.ipython
        ];
      };
    };
}
