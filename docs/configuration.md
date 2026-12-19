# YAML File Overview

CubOS runs from three YAML inputs: a gantry configuration, a deck layout,
and an experiment protocol. Start with the
[offline Quick Start](https://github.com/Ursa-Laboratories/CubOS#quick-start)
or the [local mock demonstration](sila.md#local-mock-demonstration).
These examples are bundled in the public CubOS repository and require no
access to private station files.

Save configuration YAML as UTF-8. The API reads and writes UTF-8 explicitly,
so non-ASCII names, comments, and protocol text survive editing and reloading
regardless of the server's locale.

Station-specific gantry/deck files, calibrations, and experiment protocols
are managed by your lab and may be stored in a private repository. Ask your
lab administrator for the approved files and any required access. A
workflow's configuration directory has this layout:

```text
station-configs/
  gantry/      # machine envelope, GRBL expectations, mounted instruments
  deck/        # labware placement and calibration anchors
  protocol/    # ordered experiment steps
```

Read the supplied workflow documentation before choosing files: an imported
snapshot or bundled example is not a commissioned setup for your station.

CubOS keeps generic seeds, small documented examples, and test fixtures.
Lab-specific calibrations, experiment recipes, and historical variants belong
in your lab's configuration storage. CubOS continues to own schemas,
validation, drivers, and execution.

## Select a workflow's configuration directory

Obtain the files from your lab administrator, then select the directory
containing `gantry/`, `deck/`, and `protocol/` in CubOS Operator settings.
For an API deployment, set `CUBOS_CONFIG_DIR` to that directory before
starting the API. Replace the example path below with your local directory:

```sh
export CUBOS_CONFIG_DIR="/absolute/path/to/station-configs"
```

The command-line validation and run tools also accept explicit paths to the
three YAML files; those files do not have to be inside the CubOS checkout.
Keep historical files outside the selected configuration directory. Validate
the chosen gantry, deck, and protocol together after calibrating and adapting
them to the physical station.

## Choose the file to edit

Use this page as a routing guide. The operator workflow pages carry the
detailed instructions.

| File | Edit it when | Primary docs |
| --- | --- | --- |
| Gantry YAML | Machine limits, GRBL expectations, or mounted instruments change. | [Calibrate Gantry](calibration.md) |
| Deck YAML | Labware, fixtures, holders, or labware positions change. | [Set Up Deck and Labware](deck.md) |
| Protocol YAML | Experimental steps, target wells, method arguments, or motion heights change. | [Run a Protocol with YAML](protocol-yaml.md) |

Use the CubOS deck frame in every file:

- origin: front-left-bottom reachable work volume
- `+X`: operator-right
- `+Y`: back, away from the operator
- `+Z`: up, away from the deck

Do not pre-flip signs in YAML. GRBL settings and calibration make the
controller coordinates match this frame.

![CubOS deck coordinate frame shown on the gantry](images/orientation.webp){ width="520" }
