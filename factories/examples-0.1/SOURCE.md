# Source

Open Factory Spec 0.1 translations of `factories/examples/` (the Warp examples at
`warpdotdev/warp-factory-examples@3d3bc5df1fe23192b90e1429a8bc4e91252711d4`, MIT,
see `../examples/LICENSE`).

Those examples are written in Warp's own `v1alpha1` dialect, which their README
says is not directly interchangeable with Open Factory Spec 0.1. These copies were
produced mechanically by `factories/translate-v1alpha1.py` (see its docstring for
the exact rules: `schemaVersion: "0.1"`, lower-case `workerRole`, renamed
harness auth sources, scorer `name` from its folder, Warp-only keys moved under
`x-warp`). Do not edit them by hand; re-run the script instead.

They are the plugin's conformance fixtures (`FACTORY_EXAMPLES`).
