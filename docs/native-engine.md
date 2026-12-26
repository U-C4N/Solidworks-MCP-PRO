# Independent native engine

All 94 CAD tool handlers are implemented in this repository. Version 0.7.0 replaced
the former external CAD MCP dependency and adapted mutation guard with 88 of them;
0.9.0 added six.
The protocol layer still uses the official Python MCP SDK; CAD operations use the
user's installed SOLIDWORKS SDK and licensed application. This is an automation
engine, not a replacement for the SOLIDWORKS geometry kernel.

## Execution and evidence

Native COM references stay on one bounded STA worker. Schema validation and the
operation lease precede dispatch. Existing documents require `allow_edit:true`
when opening or activating before modeling; newly created documents are editable.
A user changing the active document cannot silently redirect a mutation.

Mutations record native undo availability, snapshot the observed feature tree,
configuration, feature errors and volume, then check the resulting feature errors.
A failure attempts native undo when the original target remains active. The
receipt reports the exact verification scope; missing or ineffective undo remains
unverified. It does not claim a complete internal CAD state snapshot. Selection
marks, command mode and UI state are restored with readback checks.

Document closing protects other hidden documents from native `CloseDoc` side
effects and restores their visibility. Output collision checks remain active.
Topology references are bound to document, configuration and model revision and
must be refreshed after modeling. Tools do not expose arbitrary code execution.

## Tool catalogue

### Documents (15)

`activate_document`, `close_part`, `custom_properties`, `export`, `get_status`, `list_documents`, `make_drawing`, `new_assembly`, `new_part`, `open_assembly`, `open_part`, `rebuild`, `save_assembly`, `save_part`, `screenshot`.

### Geometry (31)

`add_boss_on_face`, `add_box`, `add_cone`, `add_counterbore_hole`, `add_cylinder`, `add_disc`, `add_extruded_profile`, `add_extruded_profile_on_face`, `add_extruded_profile_on_plane`, `add_extruded_slot`, `add_extruded_spline`, `add_hole`, `add_hole_on_face`, `add_hole_wizard`, `add_lofted_solid`, `add_plane`, `add_revolved_profile`, `add_rib`, `add_sketch`, `add_swept_pipe`, `add_swept_profile`, `add_text_on_face`, `cut_offset_pocket`, `cut_profile`, `cut_profile_on_face`, `cut_profile_through_plane`, `cut_revolve`, `cut_sketch`, `cut_slot`, `extrude_sketch`, `loft_sketches`.

### Features (26)

`add_chamfer`, `add_circular_pattern`, `add_fillet`, `add_full_round`, `add_linear_pattern`, `add_mirror`, `add_shell`, `add_thread`, `combine_bodies`, `configurations`, `delete_equation`, `delete_feature`, `list_bodies`, `list_dimensions`, `list_equations`, `list_features`, `read_sketch`, `rename_feature`, `reorder_feature`, `set_appearance`, `set_dimension`, `set_equation`, `set_equations`, `set_material`, `split_body`, `suppress_feature`.

### Assembly (17)

`add_mate`, `bom`, `check_interference`, `check_motion`, `check_printability`, `delete_component`, `delete_mate`, `get_assembly_bounding_box`, `get_bounding_box`, `get_mass_properties`, `insert_component`, `list_components`, `measure`, `measure_distance`, `replace_component`, `set_component_transform`, `suppress_mate`.

### Topology (2)

`list_edges`, `list_faces`.

### Mesh (3)

`compare_with_mesh`, `slice_mesh`, `swept_region`.

## Tested scope and remaining limits

Unit tests, protocol discovery and real native acceptance are separate checks.
The live runner of v0.7.0 has one owned fixture for each of its 88 tools, analytic geometry expectations
where applicable, explicit numeric tolerances, source hashes and cleanup evidence.
A failed prerequisite is reported as blocked, never counted as a native pass.
The engine is exercised with the external CAD MCP package uninstalled.

```powershell
.\.venv\Scripts\python.exe scripts\validate_native_core_live.py --live --group all --output artifacts\core-acceptance-new
```

This creates new scratch documents and requires an initially empty running CAD
session. It does not adopt or close existing user documents.

The six tools of 0.9.0 and its geometry corrections have their own live cases, which
`scripts\validate_live_090.py --list` shows. Both sets ran for
[0.9.1](validation-v0.9.1.md).

A successful fixture establishes the documented inputs on the tested installation.
It does not establish every optional parameter or every SOLIDWORKS version.
Printability reports remain screening evidence with unknown checks; sampled
motion and swept-region envelopes do not prove continuous collision freedom.
Mesh comparison uses tessellated native geometry with explicit tolerances.
Rendering additionally depends on the installed Visualize license and API.

Historical performance reports measure their named releases. No new engine speed
advantage is claimed without a new controlled benchmark.
