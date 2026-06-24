// Module path is provisional; adjust to the destiny-core Go import convention
// once the first module lands.
//
// Production code imports only the standard library; testify is a test-only
// dependency (see package.nix vendorHash).
module clan-destiny.net/fsflip

go 1.23

require github.com/stretchr/testify v1.9.0

require (
	github.com/davecgh/go-spew v1.1.1 // indirect
	github.com/pmezard/go-difflib v1.0.0 // indirect
	gopkg.in/yaml.v3 v3.0.1 // indirect
)
