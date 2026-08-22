{
  perSystem =
    { pkgs, ... }:
    let
      monfree = pkgs.python3Packages.callPackage ./package.nix { };
    in
    {
      packages.monfree = monfree;
      devShells.monfree = pkgs.mkShell {
        propagatedBuildInputs = [
          pkgs.ipython
        ]
        ++ monfree.nativeBuildInputs
        ++ monfree.propagatedBuildInputs;
      };
    };
}
