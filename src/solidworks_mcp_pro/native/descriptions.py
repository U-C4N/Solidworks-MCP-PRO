"""Client-facing descriptions of the native tools and their input fields.

Each text was written from the handler in documents.py, geometry.py,
features.py, assembly.py, topology.py or mesh.py. Public lengths are mm,
angles are degrees and mass is kg. Tools that are not read-only and not
document operations run as one undo step on the active document and need
edit rights: a document this session created, or one opened or activated with
allow_edit=true; otherwise they fail with DOCUMENT_NOT_AUTHORIZED.

FIELD_DESCRIPTIONS is keyed by property name; a "<tool>.<property>" key
overrides it for one tool. A description already present in contracts.json
wins over both.
"""
from __future__ import annotations


TOOL_DESCRIPTIONS: dict[str, str] = {
    # documents.py
    "get_status": (
        "Reports whether SOLIDWORKS is attached, its revision, the active document (title, path, type, unsaved "
        "changes, edit rights) and the session's current target. Never launches SOLIDWORKS. Read-only."),
    "new_part": (
        "Creates a new part from the installed default part template, makes it the active target and gives this "
        "session edit rights; nothing is saved. Fails with DEFAULT_TEMPLATE_MISSING or DOCUMENT_CREATE_FAILED."),
    "new_assembly": (
        "Creates a new assembly from the installed default assembly template, makes it the active target and gives "
        "this session edit rights; nothing is saved. Fails with DEFAULT_TEMPLATE_MISSING or DOCUMENT_CREATE_FAILED."),
    "list_documents": (
        "Lists every open document with title, path, type, unsaved-changes flag, and whether this session may edit "
        "it or opened it. Read-only; returns an empty list when SOLIDWORKS is not running."),
    "activate_document": (
        "Makes the open document with this exact title the active target. Pass allow_edit=true to authorize "
        "modeling, saving over its own file and saving on close; without it, modeling tools fail with "
        "DOCUMENT_NOT_AUTHORIZED. Fails with DOCUMENT_NOT_UNIQUE or DOCUMENT_ACTIVATION_FAILED."),
    "open_part": (
        "Opens a .sldprt, or imports a STEP, IGES, Parasolid, SAT or 3MF file as a new part, and makes it the "
        "target without overwriting anything. A native part is protected from edits unless allow_edit=true; an "
        "import is editable and returns its mass properties. Fails with FILE_NOT_FOUND, LARGE_FILE_OPT_IN_REQUIRED "
        "(over 30 MiB without allow_large), DOCUMENT_TYPE_MISMATCH or IMPORT_FORMAT_UNSUPPORTED."),
    "open_assembly": (
        "Opens a .sldasm and makes it the target without overwriting it. Edits, saving over its own file and saving "
        "on close need allow_edit=true. Fails with FILE_NOT_FOUND, LARGE_FILE_OPT_IN_REQUIRED (over 30 MiB without "
        "allow_large), DOCUMENT_TYPE_MISMATCH or DOCUMENT_OPEN_FAILED."),
    "save_part": (
        "Saves the active part to an absolute .sldprt path and verifies the file's size and SHA-256. With edit "
        "rights the document then refers to that file; without them a new path gets a copy (saved_as_copy true) and "
        "the open document keeps its own file, which it may not overwrite (DOCUMENT_NOT_AUTHORIZED). Also fails with PART_REQUIRED, DOCUMENT_TYPE_MISMATCH or NATIVE_SAVE_FAILED."),
    "save_assembly": (
        "Saves the active assembly to an absolute .sldasm path and verifies the file's size and SHA-256. With edit "
        "rights the document then refers to that file; without them a new path gets a copy (saved_as_copy true) and "
        "the open document keeps its own file, which it may not overwrite (DOCUMENT_NOT_AUTHORIZED). Also fails with ASSEMBLY_REQUIRED or NATIVE_SAVE_FAILED."),
    "close_part": (
        "Closes the active document if this session opened it or holds edit rights (DOCUMENT_NOT_AUTHORIZED "
        "otherwise). Unsaved changes in a document this server did not create fail with UNSAVED_CHANGES_PRESENT "
        "unless save=true or discard_changes=true. So do changes in parts that close with their assembly or drawing: "
        "documents names them, and save=true does not save them. save=true first re-saves the document to its "
        "existing file, which needs allow_edit=true rights and fails with DOCUMENT_READ_ONLY or SAVE_PATH_REQUIRED "
        "for a read-only or never-saved document."),
    "rebuild": (
        "Forces a rebuild of the active document (top_only=true rebuilds only the top level) and lists features "
        "that report rebuild errors with their native codes; ok is false if any feature is broken, and the "
        "rebuild is not undone. Needs edit rights (DOCUMENT_NOT_AUTHORIZED)."),
    "export": (
        "Writes the active part or assembly to STEP, STL, IGES, Parasolid or 3MF at an absolute path, chosen by "
        "file_format or the extension; the source document is not saved or renamed. STL and 3MF are in mm with "
        "fine or coarse quality or a custom deviation_mm/angle_deg, and every export preference is restored. "
        "Fails with EXPORT_FORMAT_UNSUPPORTED, EXPORT_FORMAT_MISMATCH or EXPORT_SETTINGS_RESTORE_FAILED."),
    "screenshot": (
        "Saves the active document's viewport as a PNG, JPG, TIFF or BMP image from a standard view or a from_dir "
        "direction, optionally zoomed to a box in mm; this is a viewport capture, not a photorealistic render. "
        "The camera and plane display are restored afterwards. Fails with IMAGE_FORMAT_UNSUPPORTED, "
        "SCREENSHOT_CAPTURE_FAILED or VIEW_RESTORATION_FAILED."),
    "make_drawing": (
        "Creates a drawing of the saved active part with first-angle front, top and right views, an isometric view "
        "and the model dimensions, saved as an editable .slddrw or a .pdf; the drawing is then closed and the part "
        "re-activated. On non-English installs the isometric view is found by orientation, which may change the "
        "part's view (source_view_changed). Fails with SAVED_PART_REQUIRED, DRAWING_FORMAT_UNSUPPORTED or "
        "DRAWING_ISOMETRIC_UNAVAILABLE."),

    "custom_properties": (
        "Reads, sets or deletes custom properties of the file or of one configuration. action=get returns text and "
        "evaluated text and needs no edit rights. set stores each value as text (true as Yes) and reads it back; "
        "delete refuses the whole call when a name is missing. A failed write restores the old values. Fails with "
        "PROPERTY_NOT_FOUND, PROPERTY_NOT_RETAINED, CONFIGURATION_NOT_FOUND or DOCUMENT_NOT_AUTHORIZED."),

    # geometry.py
    "add_box": (
        "Adds a block: a width_mm by height_mm rectangle sketched on the Front plane (XY) from the origin, extruded "
        "depth_mm along +Z, with named driving width and height dimensions. Changes the active part (edit rights "
        "needed). Fails with INVALID_ARGUMENT for sizes that are not positive."),
    "add_extruded_profile": (
        "Sketches a closed polygon on the Front plane (XY, mm), with optional rounded corners and rotation, and "
        "extrudes it depth_mm along +Z with optional draft; merge=false keeps a separate body. Changes the active "
        "part (edit rights needed). Fails with INVALID_ARGUMENT, DEGENERATE_GEOMETRY or RADIUS_TOO_LARGE."),
    "add_extruded_spline": (
        "Draws a closed interpolating spline through points on the Front plane (XY, mm) and extrudes it depth_mm "
        "along +Z. Changes the active part (edit rights needed). Fails with DEGENERATE_GEOMETRY or "
        "SPLINE_CREATION_FAILED."),
    "add_disc": (
        "Adds a disc: a diameter_mm circle centred at (x_mm, y_mm) on the Front plane, extruded thickness_mm along "
        "+Z, with a named diameter dimension. Changes the active part (edit rights needed). Fails with "
        "INVALID_ARGUMENT."),
    "add_cylinder": (
        "Adds a solid cylinder revolved about the Y axis: diameter_mm across, height_mm long from the origin along "
        "+Y. Changes the active part (edit rights needed). Fails with INVALID_ARGUMENT."),
    "add_cone": (
        "Adds a cone or frustum revolved about the Y axis: bottom_diameter_mm at Y=0 and top_diameter_mm (0 for a "
        "point) at height_mm. Changes the active part (edit rights needed). Fails with INVALID_ARGUMENT when the top "
        "is not smaller than the bottom."),
    "add_revolved_profile": (
        "Revolves a closed 2D profile drawn on the Front plane (mm) by angle_deg (up to 360 degrees) about axis_mm, "
        "by default the Y axis. Changes the active part (edit rights needed). Fails with PROFILE_CROSSES_AXIS, "
        "INVALID_ARGUMENT or RADIUS_TOO_LARGE."),
    "cut_revolve": (
        "Removes material by revolving a closed 2D profile on the Front plane (mm) by angle_deg about axis_mm, by "
        "default the Y axis: grooves, O-ring seats, undercuts. Changes the active part (edit rights needed). Fails "
        "with CUT_REMOVED_NOTHING when the volume does not fall, NO_SOLID_GEOMETRY, PROFILE_CROSSES_AXIS or "
        "INVALID_ARGUMENT."),
    "add_swept_pipe": (
        "Sweeps a solid round rod of diameter_mm along a 3D polyline path in mm, with circular bends of "
        "bend_radius_mm at its corners or a smooth spline path. Changes the active part (edit rights needed). Fails "
        "with CONFLICTING_PATH_CONSTRAINTS, RADIUS_TOO_LARGE or DEGENERATE_GEOMETRY."),
    "add_swept_profile": (
        "Sweeps a closed 2D profile (mm) along a 3D polyline path; the profile is sketched on a plane normal to the "
        "first path segment, with its origin at the path start. Changes the active part (edit rights needed). Fails "
        "with DEGENERATE_GEOMETRY, RADIUS_TOO_LARGE or SELF_INTERSECTING_PROFILE."),
    "add_lofted_solid": (
        "Lofts a solid through 2 to 128 sections, each a closed polygon or a circle, placed on planes parallel to "
        "Front at strictly increasing Z heights in mm; it creates the planes and sketches it needs. Changes the "
        "active part (edit rights needed). Fails with INVALID_ARGUMENT or DEGENERATE_GEOMETRY."),
    "loft_sketches": (
        "Lofts a solid through 2 to 128 existing sketches, named in loft order. Changes the active part (edit rights "
        "needed). Fails with FEATURE_NOT_UNIQUE, INVALID_ARGUMENT for a repeated sketch, or FEATURE_CREATION_FAILED."),
    "cut_profile_through_plane": (
        "Cuts a closed polygon sketched on a plane symmetrically through that plane: through all, or depth_mm in "
        "total; keep_inside=true (through all only) removes the material outside the profile instead, with a depth "
        "taken from the part bounds so it also works on SOLIDWORKS 2027. Changes the active part (edit rights "
        "needed). Fails with INVALID_ARGUMENT, NO_SOLID_GEOMETRY or FEATURE_CREATION_FAILED."),
    "add_plane": (
        "Adds a reference plane offset_mm from a base plane, or turned angle_deg about an edge or axis named in "
        "about, and returns its name. Changes the active part (edit rights needed). Fails with INVALID_ARGUMENT (an "
        "angle needs about) or PLANE_CREATION_FAILED."),
    "add_extruded_profile_on_plane": (
        "Sketches a closed polygon on a plane and extrudes it depth_mm along the plane normal (reverse flips it), "
        "with optional draft and rounded corners; points are in the plane's sketch coordinates in mm. Changes the "
        "active part (edit rights needed). Fails with PLANE_NOT_FOUND, FEATURE_NOT_UNIQUE, INVALID_ARGUMENT or "
        "RADIUS_TOO_LARGE."),
    "add_rib": (
        "Adds a rib of thickness_mm whose free edge runs from start_mm to end_mm (XY, mm) on a plane at height "
        "z_mm, growing toward the side that holds toward_mm until it meets the part's only solid body. Changes the "
        "active part (edit rights needed). Fails with INVALID_RIB_DIRECTION, RIB_BODY_AMBIGUOUS or "
        "RIB_CREATION_FAILED."),
    "add_hole": (
        "Cuts a round through-all hole of diameter_mm at model (x_mm, y_mm) into the outermost face pointing +Z, or "
        "up to 64 equal holes in one sketch and one cut through points_mm; give exactly one of the two. "
        "Changes the active part (edit rights needed). Fails with ENTITY_NOT_FOUND, PLANAR_FACE_REQUIRED or "
        "POINT_OUTSIDE_FACE."),
    "add_counterbore_hole": (
        "Cuts a through-all clearance hole plus a concentric counterbore (cbore_diameter_mm wide, cbore_depth_mm "
        "deep) at model (x_mm, y_mm) into the outermost face pointing +Z, as two cut features. Changes the active "
        "part (edit rights needed). Fails with INVALID_ARGUMENT when the counterbore is not wider than the "
        "clearance, or POINT_OUTSIDE_FACE."),
    "add_hole_on_face": (
        "Cuts a round hole of diameter_mm into a planar face at the model point (x_mm, y_mm, z_mm), through all or "
        "depth_mm deep; from_edges=true dimensions its centre to two straight edges of the face. points_mm cuts up "
        "to 64 equal holes in one feature instead of the single point. Changes the active "
        "part (edit rights needed). Fails with PLANAR_FACE_REQUIRED, POINT_OUTSIDE_FACE or ENTITY_NOT_FOUND."),
    "add_hole_wizard": (
        "Adds an ISO Hole Wizard hole (clearance, counterbore, countersink or tapped) of an installed size "
        "at a model point (mm) on a planar face, through all or depth_mm deep, and reads back its position, size "
        "and fit; thread=modeled also adds a real thread to a tapped hole. Changes the active part (edit rights "
        "needed). Fails with HOLE_STANDARD_UNAVAILABLE, HOLE_SIZE_READBACK_FAILED or POINT_OUTSIDE_FACE."),
    "add_boss_on_face": (
        "Extrudes a round boss of diameter_mm and height_mm outward from a planar face at the model point (x_mm, "
        "y_mm, z_mm); from_edges=true dimensions its centre to two straight edges of the face. Changes the active "
        "part (edit rights needed). Fails with PLANAR_FACE_REQUIRED, POINT_OUTSIDE_FACE or ENTITY_NOT_FOUND."),
    "add_extruded_profile_on_face": (
        "Sketches a closed polygon on a planar face and extrudes it depth_mm outward; 2D points are the face "
        "sketch's coordinates and 3D points must lie on the face (mm). Changes the active part (edit rights needed). "
        "Fails with PLANAR_FACE_REQUIRED, POINT_OFF_SKETCH_PLANE or RADIUS_TOO_LARGE."),
    "add_text_on_face": (
        "Writes text on a planar face at a model point (mm) and cuts it depth_mm deep, or raises it with "
        "emboss=true; height_mm is the character height and font an installed font name. Changes the active part "
        "(edit rights needed). Fails with POINT_OUTSIDE_FACE, TEXT_CREATION_FAILED or TEXT_FORMAT_READBACK_FAILED."),
    "cut_profile": (
        "Cuts a closed polygon given in model XY mm, projected onto the outermost face pointing +Z, through all or "
        "depth_mm deep, with optional rounded corners and rotation about about_mm. Changes the active part (edit "
        "rights needed). Fails with ENTITY_NOT_FOUND, DEGENERATE_GEOMETRY or RADIUS_TOO_LARGE."),
    "cut_profile_on_face": (
        "Cuts a closed polygon sketched on a planar face into the part, through all or depth_mm deep; 2D points are "
        "the face sketch's coordinates and 3D points must lie on the face (mm). Changes the active part (edit "
        "rights needed). Fails with PLANAR_FACE_REQUIRED, POINT_OFF_SKETCH_PLANE or RADIUS_TOO_LARGE."),
    "cut_offset_pocket": (
        "Cuts a pocket whose outline is a planar face's boundary moved inward by rim_mm, through all or depth_mm "
        "deep; the point (x_mm, y_mm, z_mm) must lie on that face. Changes the active part (edit rights needed). "
        "Fails with POINT_OUTSIDE_FACE, OUTLINE_CONVERSION_FAILED or POCKET_OFFSET_FAILED."),
    "cut_slot": (
        "Cuts a straight round-ended slot, length_mm overall and width_mm wide, centred at model (x_mm, y_mm) on "
        "the outermost face pointing +Z and turned angle_deg from +X, through all or depth_mm deep. Changes the "
        "active part (edit rights needed). Fails with INVALID_ARGUMENT when the length does not exceed the width."),
    "add_extruded_slot": (
        "Extrudes a round-ended slot of width_mm from start_mm to end_mm (Front plane XY, mm) depth_mm along +Z. "
        "Changes the active part (edit rights needed). Fails with INVALID_ARGUMENT or DEGENERATE_GEOMETRY."),
    "extrude_sketch": (
        "Extrudes an existing sketch as a boss, depth_mm blind (reverse flips the direction) or up to the face "
        "named in up_to. Changes the active part (edit rights needed). Fails with FEATURE_NOT_UNIQUE, "
        "INVALID_ARGUMENT (give exactly one of depth_mm and up_to) or FEATURE_REBUILD_ERROR."),
    "add_sketch": (
        "Creates a sketch on a plane: a chain of line, arc and spline segments from start_mm in the plane's sketch "
        "coordinates (mm), for later use by extrude_sketch, cut_sketch or loft_sketches. Changes the active part "
        "(edit rights needed). Fails with INVALID_ARGUMENT, TANGENCY_MISMATCH or SPLINE_TANGENCY_UNSUPPORTED."),
    "cut_sketch": (
        "Cuts an existing closed sketch into the part, through all or depth_mm deep (reverse flips the direction). "
        "Changes the active part (edit rights needed). Fails with FEATURE_NOT_UNIQUE or FEATURE_CREATION_FAILED."),

    # features.py
    "list_bodies": (
        "Lists the solid bodies of the active part with an ID (valid until the next model change), name, volume in "
        "mm3 and approximate bounding box in mm. Read-only; fails with PART_REQUIRED."),
    "combine_bodies": (
        "Combines solid bodies with add, subtract or intersect: main is the body kept and tools the others (all "
        "other bodies when omitted), by body name or list_bodies ID. Changes the active part (edit rights needed). "
        "Fails with INVALID_BODY_SET, BODY_NOT_UNIQUE or STALE_BODY_REFERENCE."),
    "split_body": (
        "Splits the active part's solid body along a plane into separate bodies inside the same part; no files are "
        "written. Changes the active part (edit rights needed). Fails with SPLIT_DID_NOT_INTERSECT or "
        "FEATURE_NOT_UNIQUE."),
    "add_thread": (
        "Adds a modeled metric thread (such as M10x1.5) of length_mm starting at the circular edge centred at "
        "(x_mm, y_mm, z_mm); internal=true threads a hole, otherwise a shaft. Changes the active part (edit rights "
        "needed). Fails with INVALID_ARGUMENT, INVALID_THREAD_SIZE or THREAD_EDGE_NOT_UNIQUE."),
    "add_fillet": (
        "Rounds edges with radius_mm, all edges by default or those an edge selector picks; radii_at_mm makes a "
        "variable fillet with radii at edge endpoints and skip_shorter_mm ignores short edges. Changes the active "
        "part (edit rights needed). Fails with NO_EDGES, ENTITY_NOT_FOUND or FILLET_ENDPOINT_NOT_FOUND."),
    "add_full_round": (
        "Adds a full-round fillet over the planar face found by the face reference and the point (x_mm, y_mm, "
        "z_mm), between its nearest pair of opposite parallel side faces. Changes the active part (edit rights "
        "needed). Fails with PLANAR_FACE_REQUIRED or FULL_ROUND_SIDES_AMBIGUOUS."),
    "add_chamfer": (
        "Chamfers edges by distance_mm at angle_deg (default 45 degrees): all edges or those an edge selector picks; "
        "from_face sets the face the distance is measured on, and direction_verified reports whether the face area "
        "confirmed it. Changes the active part (edit rights needed). Fails with NO_EDGES, CHAMFER_REFERENCE_MISMATCH "
        "or CHAMFER_DIRECTION_UNVERIFIED."),
    "add_linear_pattern": (
        "Repeats a feature (default: the last solid feature) count times, spacing_mm apart, along a signed world "
        "axis. Changes the active part (edit rights needed). Fails with INVALID_ARGUMENT, FEATURE_NOT_UNIQUE or "
        "NO_SEED_FEATURE."),
    "add_circular_pattern": (
        "Repeats a feature (default: the last solid feature) count times, equally spaced around a Z-parallel axis "
        "through (center_x_mm, center_y_mm); it adds the reference planes and axis it needs. Changes the active part "
        "(edit rights needed). Fails with INVALID_ARGUMENT, PATTERN_AXIS_FAILED or NO_SEED_FEATURE."),
    "add_mirror": (
        "Mirrors features (default: the last solid feature) across a plane, or across a new plane offset_mm from "
        "it. Changes the active part (edit rights needed). Fails with FEATURE_NOT_UNIQUE, INVALID_ARGUMENT or "
        "FEATURE_CREATION_FAILED."),
    "add_shell": (
        "Hollows the part to a wall of thickness_mm, removing the open faces (default the outermost face pointing "
        "+Z; a list, or none for a closed hollow). Changes the active part (edit rights needed). Fails with "
        "ENTITY_NOT_FOUND, SHELL_CREATION_UNVERIFIED or SHELL_THICKNESS_UNVERIFIED."),
    "set_dimension": (
        "Sets a driving dimension, named exactly as list_dimensions shows it, to value_mm (mm for linear, degrees "
        "for angular), rebuilds, verifies the value and returns new mass properties; a failed change is rolled "
        "back. Changes the active document (edit rights needed). Fails with DIMENSION_NOT_FOUND, "
        "DIMENSION_NOT_DRIVING or DIMENSION_POSTCONDITION_FAILED."),
    "list_dimensions": (
        "Lists the dimensions of every feature in the active document with exact name (for set_dimension), owning "
        "feature, value, unit (mm or deg) and whether it is driving; contains filters by name. Read-only."),
    "read_sketch": (
        "Reads a 2D or 3D sketch by exact name: each segment's type, construction flag, length and points in model "
        "mm, plus its dimensions and whether it is fully defined. Read-only; fails with FEATURE_NOT_UNIQUE or "
        "SKETCH_REQUIRED."),
    "list_features": (
        "Lists the feature tree of the active document, subfeatures included, with name, type, parent, suppression "
        "state and native error code. user_only leaves out folders, planes, axes and the origin; compact, fields, "
        "limit and offset shorten the answer. Read-only."),
    "rename_feature": (
        "Renames a feature and reads the name back; dimensions such as D1@<name> follow the new name. Changes the "
        "active document (edit rights needed). Fails with FEATURE_NOT_UNIQUE, FEATURE_NAME_TAKEN or "
        "REFERENCING_EQUATIONS_PRESENT when an equation mentions the feature."),
    "configurations": (
        "Lists, adds, activates or deletes configurations, or sets one driving dimension in this, all or named "
        "configurations and reads each value back. list needs no edit rights; add does not activate the new one; "
        "a failed write is undone. Fails with CONFIGURATION_EXISTS, CONFIGURATION_NOT_FOUND, CONFIGURATION_ACTIVE, "
        "DERIVED_CONFIGURATIONS_PRESENT, DIMENSION_NOT_RETAINED or DOCUMENT_NOT_AUTHORIZED."),
    "delete_feature": (
        "Deletes a feature by exact name, with its absorbed sketches unless with_absorbed=false. Run dry_run=true "
        "first to see its child features, absorbed sketches and the equations that use it; deleting children or "
        "equations needs with_children=true or with_equations=true (DEPENDENT_FEATURES_PRESENT, "
        "REFERENCING_EQUATIONS_PRESENT). Changes the active document (edit rights needed); also fails with "
        "FEATURE_NOT_UNIQUE or FEATURE_DELETE_FAILED."),
    "suppress_feature": (
        "Suppresses (suppress=true) or unsuppresses a feature by exact name, then rebuilds and verifies; an "
        "unverified change is rolled back. Changes the active document (edit rights needed). Fails with "
        "FEATURE_NOT_UNIQUE, FEATURE_SUPPRESSION_FAILED or FEATURE_SUPPRESSION_POSTCONDITION_FAILED."),
    "reorder_feature": (
        "Moves a feature in the tree to sit before the feature named in before, then rebuilds and verifies the "
        "order. Changes the active document (edit rights needed). Fails with FEATURE_NOT_UNIQUE or "
        "FEATURE_REORDER_FAILED when history dependencies forbid the move."),
    "set_appearance": (
        "Sets the colour (rgb 0..255) and/or transparency (0..1) of the active document, or of one assembly "
        "component, and verifies the readback; the material and the file are unchanged. Changes the active "
        "document (edit rights needed). Fails with INVALID_ARGUMENT, COMPONENT_NOT_FOUND or "
        "APPEARANCE_READBACK_FAILED."),
    "set_material": (
        "Assigns an installed engineering material by exact name, or a custom density_kg_m3-only material written "
        "to the PRO workspace, then rebuilds and returns new mass properties in kg. Changes the active part (edit "
        "rights needed). Fails with MATERIAL_NOT_UNIQUE, MATERIAL_READBACK_FAILED or MATERIAL_DENSITY_UNVERIFIED."),
    "set_equation": (
        "Adds or replaces one equation with a quoted left side, such as \"Width\" = 40mm, evaluates it and rebuilds; "
        "a failure restores the previous equations. Changes the active document (edit rights needed). Fails with "
        "INVALID_EQUATION, EQUATION_REJECTED or EQUATION_POSTCONDITION_FAILED."),
    "set_equations": (
        "Adds or replaces 1 to 256 equations in one batch, evaluates them and rebuilds; any failure restores the "
        "previous equations. Changes the active document (edit rights needed). Fails with INVALID_EQUATION, "
        "DUPLICATE_EQUATION or EQUATION_POSTCONDITION_FAILED."),
    "list_equations": (
        "Lists the active document's equations with index, text, left-side name, evaluated value, global flag and "
        "validity; a disabled one has no name and disabled=true. Read-only."),
    "delete_equation": (
        "Deletes one equation by left-side name or list index, evaluates and rebuilds; a broken result restores the "
        "previous equations. Changes the active document (edit rights needed). Fails with EQUATION_NOT_UNIQUE or "
        "EQUATION_DELETE_POSTCONDITION_FAILED."),

    # assembly.py
    "delete_mate": (
        "Deletes a mate of the active assembly by exact feature name and verifies it is gone. Changes the assembly "
        "(edit rights needed). Fails with MATE_REQUIRED, FEATURE_NOT_UNIQUE or MATE_DELETE_FAILED."),
    "suppress_mate": (
        "Suppresses (suppress=true) or unsuppresses a mate of the active assembly by exact feature name and "
        "verifies the state. Changes the assembly (edit rights needed). Fails with MATE_REQUIRED or "
        "MATE_SUPPRESSION_FAILED."),
    "delete_component": (
        "Removes one component instance, by exact name such as bracket-1, from the active assembly and verifies it "
        "is gone; its file is untouched. Changes the assembly (edit rights needed). Fails with COMPONENT_NOT_FOUND "
        "or COMPONENT_DELETE_FAILED."),
    "get_mass_properties": (
        "Measures the active part or assembly in SI-based units: mass in kg, volume in mm3, surface area in mm2 and "
        "centre of mass in mm. Read-only; does not rebuild or save. Fails with NO_ACTIVE_DOCUMENT or "
        "NO_SOLID_GEOMETRY."),
    "get_bounding_box": (
        "Returns the exact solid-body extents of the active part or assembly: min, max and size per axis in mm. "
        "Read-only; fails with NO_ACTIVE_DOCUMENT or NO_SOLID_GEOMETRY."),
    "check_printability": (
        "Screens the active part for 3D printing with up as the build direction: faces overhanging more than "
        "overhang_deg degrees, and with min_wall_mm, thin walls between opposed planar faces. It is a "
        "tessellation screen, not a certification; status is pass, fail or unknown. Read-only; fails with "
        "PART_REQUIRED or INVALID_ARGUMENT."),
    "insert_component": (
        "Inserts a .sldprt or .sldasm file into the active assembly with its origin at (x_mm, y_mm, z_mm) and "
        "verifies the placement; fixed chooses fixed or floating, and a source file opened for the insert is closed "
        "again. Changes the assembly (edit rights needed). Fails with INVALID_COMPONENT_PATH, COMPONENT_LOAD_FAILED "
        "or COMPONENT_INSERT_FAILED."),
    "list_components": (
        "Lists every component at all levels of the active assembly with name, file, configuration, suppression, "
        "fixed and visible state, and placement matrix with position in mm. Read-only; fails with "
        "ASSEMBLY_REQUIRED."),
    "replace_component": (
        "Replaces the component instance name with another .sldprt or .sldasm file at the same placement, "
        "reattaching mates when reattach_mates=true. Changes the assembly (edit rights needed). Fails with "
        "INVALID_COMPONENT_PATH, COMPONENT_REPLACE_FAILED or COMPONENT_REPLACE_UNVERIFIED."),
    "set_component_transform": (
        "Places a floating component at (x_mm, y_mm, z_mm) with rotations rx_deg, ry_deg and rz_deg in degrees "
        "about the assembly X, Y and Z axes (applied in that order), solves mates and verifies the exact placement; "
        "on failure the old placement is restored. Changes the assembly (edit rights needed). Fails with "
        "COMPONENT_FIXED, TRANSFORM_SOLVE_FAILED or TRANSFORM_READBACK_MISMATCH."),
    "add_mate": (
        "Mates face_a of comp_a to face_b of comp_b: coincident, concentric, perpendicular, parallel, tangent, "
        "distance (distance_mm), angle (angle_deg) or lock; flip reverses the alignment. Changes the assembly (edit "
        "rights needed). Fails with ENTITY_NOT_FOUND, MATE_CREATION_FAILED or MATE_DIMENSION_UNVERIFIED."),
    "check_interference": (
        "Detects interference between the components of the active assembly and returns each clash with its "
        "components and volume in mm3; detection settings are restored. Read-only; fails with "
        "COMPONENT_NOT_RESOLVED or INTERFERENCE_CLEANUP_FAILED."),
    "measure_distance": (
        "Measures the minimum distance in mm from part component component_a to exactly one target: another part "
        "component, a point or an infinite axis, with both closest points. Read-only; nothing is inserted. Fails "
        "with INVALID_ARGUMENT, COMPONENT_NOT_FOUND or DISTANCE_SCOPE_UNSUPPORTED."),
    "measure": (
        "Measures one face or edge, or the relation of two, and returns only what SOLIDWORKS could measure: "
        "distance, normal and centre distance, length, perimeter, radius and diameter in mm, area in mm2, angle in "
        "degrees. The user's selection is restored. Read-only; fails with ENTITY_NOT_FOUND, STALE_ENTITY_REFERENCE "
        "or MEASUREMENT_UNAVAILABLE."),
    "bom": (
        "Counts the components of the active assembly by file and configuration: every part, or the first level "
        "only. Suppressed, envelope and excluded components are left out and counted as skipped. Optionally adds "
        "custom properties and writes a UTF-8 .csv; the assembly is not changed. Fails with ASSEMBLY_REQUIRED, "
        "INVALID_PATH or OUTPUT_EXISTS."),
    "check_motion": (
        "Steps a driving dimension of the active assembly through values (mm or degrees), checks interference and "
        "optional minimum distances at each one, then restores the dimension and component positions; only the "
        "sampled positions are checked. Needs edit rights. Fails with DRIVING_DIMENSION_REQUIRED, "
        "MOTION_DIMENSION_REJECTED or MOTION_RESTORE_FAILED."),
    "get_assembly_bounding_box": (
        "Returns the exact solid-body extents of the active assembly: min, max and size per axis in mm. Read-only; "
        "fails with ASSEMBLY_REQUIRED or NO_SOLID_GEOMETRY."),

    # topology.py
    "list_faces": (
        "Lists the faces of the active document, or of one assembly component in its own frame, with ID, index, "
        "surface type, area in mm2, bounds, centre and normal, and radius in mm for cylinders; IDs expire when the "
        "model changes. compact, fields, limit and offset shorten the answer. Read-only; fails with COMPONENT_NOT_RESOLVED or TOPOLOGY_LIMIT."),
    "list_edges": (
        "Lists edges with ID, type (line, circle, other), length, ends and midpoint in mm, plus centre, axis and "
        "radius for circles; filter by face, feature, a box or a minimum length. IDs expire when the model changes. "
        "compact, fields, limit and offset shorten the answer. "
        "Read-only; fails with ENTITY_NOT_FOUND or INVALID_ARGUMENT."),

    # mesh.py
    "slice_mesh": (
        "Cuts an STL or 3MF mesh file with planes across axis at heights_mm and returns each section's loops, "
        "segments in mm and area in mm2; it does not need SOLIDWORKS. Read-only; fails with MESH_NOT_FOUND, "
        "MESH_FORMAT_UNSUPPORTED or MESH_TRIANGLE_LIMIT."),
    "compare_with_mesh": (
        "Compares the active document with an STL or 3MF mesh by slicing both at heights_mm along axis: area "
        "difference in mm2 and sampled boundary distance in mm per height. An approximate check, not proof of "
        "equal geometry. Read-only; fails with MESH_NOT_FOUND or COMPARISON_BUDGET_EXCEEDED."),
    "swept_region": (
        "Samples the space a component sweeps while a driving dimension steps through values: it slices the "
        "component at heights_mm along axis at each value and returns one convex outline per height in mm, grown by "
        "margin_mm, then restores the dimension. Needs edit rights. Fails with DRIVING_DIMENSION_REQUIRED, "
        "MOTION_RESTORE_FAILED or FRAME_TRANSFORM_UNSUPPORTED."),
}


_FACE = ("Face reference: an ID or #index from list_faces, or a direction alias (+x, -x, +y, -y, +z, -z, front, "
         "back, top, bottom, right, left) for the outermost face pointing that way, or feature:<name>:<+x|-x|+y|"
         "-y|+z|-z> for the planar face of that feature, which stays valid after model changes.")
_PLANE = "Plane: front (XY), top (XZ), right (YZ), or the exact name of a plane feature."
_EDGES = ("Edge selector: all, x, y, z, vertical, horizontal, feature:<name>, <face>:outline, or comma-separated "
          "edge IDs or indexes from list_edges.")
_THROUGH = "Cut depth in mm; null cuts through all."
_POLYGON = ("Closed polygon vertices in mm as [x, y] pairs in sketch coordinates, or [x, y, z] points on the sketch "
            "plane; at least 3, the closing edge is implied.")
_FACE_POLYGON = ("Closed polygon vertices in mm: [x, y] in the face sketch's coordinates, or [x, y, z] model points "
                 "on the face; at least 3.")
_MESH = "Path of an existing STL or 3MF mesh file; STL coordinates are mm."
_NATIVE_FILE = "Absolute path of an existing .sldprt or .sldasm file."


FIELD_DESCRIPTIONS: dict[str, str] = {
    # Shared field names.
    "name": "Name to give the new feature; the default is shown in the schema.",
    "x_mm": "Model X coordinate in mm.",
    "y_mm": "Model Y coordinate in mm.",
    "z_mm": "Model Z coordinate in mm.",
    "width_mm": "Width in mm.",
    "height_mm": "Height in mm.",
    "depth_mm": _THROUGH,
    "diameter_mm": "Diameter in mm.",
    "thickness_mm": "Thickness in mm.",
    "length_mm": "Length in mm.",
    "points_mm": _POLYGON,
    "corner_radii_mm": ("Corner rounding in mm: one radius for every vertex, a list with one radius per vertex "
                        "(0 keeps that corner sharp), or null for sharp corners."),
    "rotate_deg": "Rotation of the profile in degrees, counter-clockwise in the sketch plane about about_mm.",
    "about_mm": "Rotation centre [x, y] in mm; null uses the sketch origin.",
    "draft_deg": "Draft angle in degrees, below 90 in magnitude; positive tapers inward, negative outward.",
    "merge": "true merges the result into touching bodies; false keeps it a separate body.",
    "angle_deg": "Angle in degrees.",
    "offset_mm": "Offset in mm.",
    "profile_mm": "Closed 2D profile vertices in mm as [x, y] pairs; at least 3.",
    "path_mm": "Path vertices in mm as [x, y, z] (or [x, y]) points; at least 2, open.",
    "bend_radius_mm": "Radius in mm of the circular bend at each interior path corner; 0 keeps sharp corners.",
    "plane": _PLANE,
    "face": _FACE,
    "from_edges": ("true adds driving dimensions from the circle centre to the two nearest nonparallel straight "
                   "edges of the face."),
    "reverse": "true extrudes or cuts in the opposite direction of the sketch normal.",
    "sketch": "Exact name of an existing sketch feature.",
    "edges": _EDGES,
    "size": "Standard size designation.",
    "start_mm": "Start point [x, y] in mm.",
    "end_mm": "End point [x, y] in mm.",
    "heights_mm": "Section heights in mm along axis; at most 256.",
    "axis": "Section axis: x, y or z.",
    "frame": ("Coordinate frame label for the mesh: object, model or world. It only labels the result; no "
              "alignment is applied."),
    "path": "Absolute file path; ~ and %VAR% are expanded.",
    "component": "Exact component instance name in the active assembly, such as bracket-1.",
    "suppress": "true suppresses, false unsuppresses.",
    "allow_edit": ("true authorizes modeling, saving over this document's own file and saving on close; false "
                   "keeps the document protected from edits."),
    "allow_large": "true allows a file larger than 30 MiB.",
    "values": "Dimension values to sample, 1 to 128: mm for a linear dimension, degrees for an angular one.",
    "equation": "One equation with a quoted left side, such as \"Width\" = 40mm.",
    "dimension_name": "Exact dimension name as list_dimensions shows it, such as D1@Boss-Extrude1.",
    "feature_name": "Exact name of the feature to repeat; null uses the last solid feature.",
    "count": "Total number of instances, the original included: 2 to 10000.",
    "distance_mm": "Distance in mm.",
    "limit": "Return at most this many rows, 1 to 500, and add total and next_offset; null returns all.",
    "offset": "Skip this many rows; pass next_offset to get the next page.",
    "compact": ("true returns values that are the same in every row once under common, and each row as an array in "
                "the order of columns, rounded to 6 decimals."),
    "properties": "Custom property names to add to each row, 1 to 32; null for none.",

    # documents.py
    "activate_document.title": "Exact title of an open document, as list_documents shows it.",
    "activate_document.allow_edit": ("true authorizes modeling, saving over this document's own file and saving on "
                                     "close; false does not take back rights given earlier in this session."),
    "open_part.path": ("Absolute path of an existing .sldprt, or of a STEP, IGES, Parasolid, SAT or 3MF file to "
                       "import; ~ and %VAR% are expanded."),
    "open_assembly.path": "Absolute path of an existing .sldasm file; ~ and %VAR% are expanded.",
    "save_part.path": "Absolute .sldprt path to write; .sldprt is added when missing; ~ and %VAR% are expanded.",
    "save_assembly.path": "Absolute .sldasm path to write; .sldasm is added when missing; ~ and %VAR% are expanded.",
    "close_part.save": "true re-saves the document to its existing file before closing; this needs edit rights.",
    "close_part.discard_changes": ("true closes without saving and drops unsaved changes, which may be the user's; "
                                   "not together with save."),
    "rebuild.top_only": "true rebuilds only the top-level document, not referenced subassemblies and parts.",
    "export.path": ("Absolute output path; .step/.stp, .stl, .igs/.iges, .x_t/.x_b or .3mf chooses the format when "
                    "file_format is null; ~ and %VAR% are expanded."),
    "export.file_format": "step, stl, iges, parasolid or 3mf; null takes the format from the path extension.",
    "export.quality": "STL/3MF tessellation preset: fine or coarse.",
    "export.deviation_mm": "Custom STL/3MF chord deviation in mm, positive; null keeps the current setting.",
    "export.angle_deg": ("Custom STL/3MF angle tolerance in degrees, between 0 and 180; null keeps the current "
                         "setting."),
    "export.per_component": "true writes one STL file per assembly component next to path (STL only).",
    "screenshot.path": "Absolute image path: .png (default), .jpg, .tif or .bmp; ~ and %VAR% are expanded.",
    "screenshot.view": "Standard view: iso, isometric, front, back, left, right, top, bottom, trimetric or dimetric.",
    "screenshot.zoom_mm": "Zoom box as two [x, y, z] corner points in mm; null fits the whole model.",
    "screenshot.show_planes": "true shows reference planes and axes in the image.",
    "screenshot.from_dir": "Direction [x, y, z] from the model toward the camera; overrides view when given.",
    "make_drawing.path": "Absolute output path: .slddrw (default, editable) or .pdf; ~ and %VAR% are expanded.",

    "custom_properties.action": "get, set or delete.",
    "custom_properties.configuration": "Exact configuration name; empty for the properties of the file itself.",
    "custom_properties.properties": "For set: 1 to 64 names with text, number or boolean values.",
    "custom_properties.names": "For delete: 1 to 64 property names.",

    # geometry.py
    "add_box.width_mm": "Block size along X in mm.",
    "add_box.height_mm": "Block size along Y in mm.",
    "add_box.depth_mm": "Extrusion depth along +Z in mm.",
    "add_extruded_profile.depth_mm": "Extrusion depth along +Z in mm.",
    "add_extruded_spline.points_mm": "Spline through-points [x, y] in mm on the Front plane; at least 3; it closes itself.",
    "add_extruded_spline.depth_mm": "Extrusion depth along +Z in mm.",
    "add_disc.diameter_mm": "Disc diameter in mm.",
    "add_disc.thickness_mm": "Extrusion thickness along +Z in mm.",
    "add_disc.x_mm": "Centre X on the Front plane in mm.",
    "add_disc.y_mm": "Centre Y on the Front plane in mm.",
    "add_cylinder.diameter_mm": "Cylinder diameter in mm.",
    "add_cylinder.height_mm": "Cylinder length along +Y in mm.",
    "add_cone.bottom_diameter_mm": "Diameter at Y=0 in mm.",
    "add_cone.top_diameter_mm": "Diameter at height_mm in mm; 0 makes a pointed cone; smaller than the bottom.",
    "add_cone.height_mm": "Cone height along +Y in mm.",
    "add_revolved_profile.profile_mm": ("Closed profile vertices [x, y] in mm on the Front plane; it must stay on "
                                        "one side of the axis."),
    "add_revolved_profile.angle_deg": "Revolve angle in degrees, above 0 and up to 360.",
    "add_revolved_profile.axis_mm": "Axis as two [x, y] points in mm on the Front plane; null uses the Y axis.",
    "cut_revolve.profile_mm": ("Closed profile vertices [x, y] in mm on the Front plane; it must stay on one side "
                               "of the axis and reach into the solid."),
    "cut_revolve.angle_deg": "Revolve angle in degrees, above 0 and up to 360.",
    "cut_revolve.axis_mm": "Axis as two [x, y] points in mm on the Front plane; null uses the Y axis.",
    "add_swept_pipe.diameter_mm": "Rod diameter in mm.",
    "add_swept_pipe.smooth": "true runs a smooth spline through the path points; it cannot be combined with bend_radius_mm.",
    "add_swept_profile.profile_mm": ("Closed profile vertices [x, y] in mm on the plane normal to the first path "
                                     "segment, origin at the path start."),
    "add_lofted_solid.profiles_mm": ("Sections in loft order: each a closed polygon of [x, y] points in mm, or "
                                     "{\"center_mm\": [x, y], \"diameter_mm\": d} for a circle."),
    "add_lofted_solid.heights_mm": "Z height in mm of each section's plane, strictly increasing, one per section.",
    "loft_sketches.sketches": "Exact sketch names in loft order, 2 to 128, no repeats.",
    "cut_profile_through_plane.depth_mm": ("Total cut depth in mm, split evenly on both sides of the plane; null "
                                           "cuts through all."),
    "cut_profile_through_plane.keep_inside": ("true keeps only the material inside the profile and removes the rest; "
                                              "through-all cuts only."),
    "add_plane.base": "Base plane: front, top, right or the exact name of a plane feature.",
    "add_plane.offset_mm": "Offset from the base plane in mm; negative goes to the other side.",
    "add_plane.angle_deg": "Rotation in degrees about the about reference, below 180 in magnitude; 0 for an offset plane.",
    "add_plane.about": "Axis feature name or edge reference to rotate about; required when angle_deg is not 0.",
    "add_plane.name": "Name for the new plane; null keeps the SOLIDWORKS name.",
    "add_extruded_profile_on_plane.depth_mm": "Extrusion depth in mm along the plane normal.",
    "add_rib.start_mm": "Start of the rib's free edge as [x, y] in mm.",
    "add_rib.end_mm": "End of the rib's free edge as [x, y] in mm.",
    "add_rib.toward_mm": "A point [x, y] in mm on the side of the edge where the rib material grows.",
    "add_rib.thickness_mm": "Rib thickness in mm.",
    "add_rib.z_mm": "Height in mm of the plane, parallel to Front, that holds the rib's free edge.",
    "add_hole.diameter_mm": "Hole diameter in mm.",
    "add_hole.points_mm": "1 to 64 hole centres [x, y] in model mm, instead of x_mm and y_mm.",
    "add_counterbore_hole.clearance_diameter_mm": "Through-hole diameter in mm.",
    "add_counterbore_hole.cbore_diameter_mm": "Counterbore diameter in mm; larger than the clearance diameter.",
    "add_counterbore_hole.cbore_depth_mm": "Counterbore depth in mm.",
    "add_hole_on_face.diameter_mm": "Hole diameter in mm.",
    "add_hole_on_face.points_mm": "1 to 64 hole centres [x, y, z] in model mm, instead of x_mm, y_mm and z_mm.",
    "add_hole_wizard.kind": "Hole type: clearance, counterbore, countersink or tapped.",
    "add_hole_wizard.size": "Installed ISO hole-table size: M6 for clearance holes, M6x1.0 for tapped holes.",
    "add_hole_wizard.depth_mm": "Hole depth in mm; null makes a through hole.",
    "add_hole_wizard.fit": "Clearance fit: close, normal or loose.",
    "add_hole_wizard.thread": "Tapped-hole thread: cosmetic, or modeled to add a real thread feature.",
    "add_hole_wizard.name": "Name for the hole feature; null uses HoleWizard.",
    "add_boss_on_face.diameter_mm": "Boss diameter in mm.",
    "add_boss_on_face.height_mm": "Boss height in mm above the face.",
    "add_extruded_profile_on_face.points_mm": _FACE_POLYGON,
    "add_extruded_profile_on_face.depth_mm": "Extrusion depth in mm outward from the face.",
    "add_text_on_face.text": "Text to write, 1 to 4096 characters.",
    "add_text_on_face.height_mm": "Character height in mm.",
    "add_text_on_face.depth_mm": "Cut depth, or emboss height, in mm.",
    "add_text_on_face.emboss": "true raises the text; false cuts it into the face.",
    "add_text_on_face.font": "Installed font name; null uses the default font.",
    "cut_profile.points_mm": ("Closed polygon vertices [x, y] in model XY mm, projected onto the outermost face "
                              "pointing +Z; at least 3."),
    "cut_profile_on_face.points_mm": _FACE_POLYGON,
    "cut_offset_pocket.rim_mm": "Rim width in mm left between the face boundary and the pocket.",
    "cut_slot.length_mm": "Overall slot length in mm, end to end; must exceed width_mm.",
    "cut_slot.width_mm": "Slot width in mm.",
    "cut_slot.x_mm": "Slot centre X in mm.",
    "cut_slot.y_mm": "Slot centre Y in mm.",
    "cut_slot.angle_deg": "Slot direction in degrees, counter-clockwise from +X.",
    "add_extruded_slot.start_mm": "Centre of the first slot end [x, y] in mm on the Front plane.",
    "add_extruded_slot.end_mm": "Centre of the second slot end [x, y] in mm on the Front plane.",
    "add_extruded_slot.width_mm": "Slot width in mm.",
    "add_extruded_slot.depth_mm": "Extrusion depth along +Z in mm.",
    "extrude_sketch.depth_mm": "Blind depth in mm; null requires up_to.",
    "extrude_sketch.up_to": "Face reference to extrude up to; null uses depth_mm.",
    "add_sketch.start_mm": "Start point [x, y] in mm in the plane's sketch coordinates.",
    "add_sketch.segments": ("Chain of 1 to 4096 segments in mm, each one object: {\"line\": [x, y]}, "
                            "{\"arc\": [x, y], \"through\": [x, y]}, {\"arc\": [x, y], \"tangent\": true} or "
                            "{\"spline\": [[x, y], ...]}; tangent=true on a line or arc requires "
                            "tangency with the line or arc before it."),
    "add_sketch.name": "Name for the new sketch; null keeps the SOLIDWORKS name.",

    # features.py
    "combine_bodies.operation": "add, subtract or intersect (aliases: union, cut, common).",
    "combine_bodies.main": "Body kept by the operation: body name or ID from list_bodies.",
    "combine_bodies.tools": "Tool bodies by name or list_bodies ID; null uses every other body.",
    "add_thread.size": "Metric thread as diameter x pitch in mm, such as M10x1.5; a hole needs its tap-drill diameter.",
    "add_thread.length_mm": "Thread length in mm.",
    "add_thread.x_mm": "X of the starting circular edge's centre in mm.",
    "add_thread.y_mm": "Y of the starting circular edge's centre in mm.",
    "add_thread.z_mm": "Z of the starting circular edge's centre in mm.",
    "add_thread.internal": "true threads a hole (tap); false threads a shaft (die).",
    "add_fillet.radius_mm": "Fillet radius in mm.",
    "add_fillet.radii_at_mm": ("Variable-radius controls as [x, y, z, radius] in mm, each at an endpoint of a "
                               "selected edge; null for a constant radius."),
    "add_fillet.skip_shorter_mm": "Leave out edges shorter than this length in mm; null keeps all.",
    "add_fillet.tangent_propagation": "true continues the fillet along tangent edges.",
    "add_chamfer.distance_mm": "Chamfer distance in mm.",
    "add_chamfer.angle_deg": "Chamfer angle in degrees, strictly between 0 and 90.",
    "add_chamfer.from_face": "Face the distance is measured on; every chamfered edge must lie on it; null for none.",
    "add_chamfer.tangent_propagation": "true continues the chamfer along tangent edges.",
    "add_linear_pattern.spacing_mm": "Distance between neighbouring instances in mm.",
    "add_linear_pattern.direction": "Signed world axis: +x, -x, +y, -y, +z or -z (x means +x).",
    "add_circular_pattern.center_x_mm": "X of the Z-parallel pattern axis in mm.",
    "add_circular_pattern.center_y_mm": "Y of the Z-parallel pattern axis in mm.",
    "add_mirror.plane": "Mirror plane: front, top, right or the exact name of a plane feature.",
    "add_mirror.offset_mm": "Offset in mm of a new mirror plane from plane; 0 mirrors across plane itself.",
    "add_mirror.features": "Exact names of the features to mirror; null uses the last solid feature.",
    "add_shell.thickness_mm": "Wall thickness in mm.",
    "add_shell.open_face": "Face reference to remove, a list of them, or none for a closed hollow shell.",
    "set_dimension.value_mm": "New value: mm for a linear dimension, degrees for an angular one.",
    "list_dimensions.contains": "Case-insensitive text matched against dimension and feature names; null lists all.",
    "list_features.user_only": "true leaves out folders, planes, axes and the origin.",
    "list_features.fields": "Row keys to return: name, type, parent, suppressed, error_code, warning; null for all.",
    "rename_feature.name": "Exact current feature name.",
    "rename_feature.new_name": "New name, not used by another feature; no @ or double quote.",
    "configurations.action": "list, add, activate, delete or set_dimension.",
    "configurations.name": "Configuration to add, activate or delete.",
    "configurations.parent": "For add: configuration to derive the new one from; null for a top-level one.",
    "configurations.description": "For add: description text.",
    "configurations.dimension_name": "For set_dimension: exact dimension name from list_dimensions.",
    "configurations.value_mm": "For set_dimension: mm for a linear dimension, degrees for an angular one.",
    "configurations.scope": "For set_dimension: this (active), all or named configurations.",
    "configurations.configurations": "Configuration names for scope=named.",
    "read_sketch.name": "Exact name of the sketch feature.",
    "delete_feature.name": "Exact name of the feature to delete.",
    "delete_feature.with_children": "true also deletes features that depend on it.",
    "delete_feature.with_equations": "true also deletes equations that reference it.",
    "delete_feature.dry_run": "true only reports the children, absorbed sketches and equations that would be affected.",
    "delete_feature.with_absorbed": "true also deletes the sketches the feature absorbed; false keeps them.",
    "suppress_feature.name": "Exact feature name.",
    "reorder_feature.name": "Exact name of the feature to move.",
    "reorder_feature.before": "Exact name of the feature it should come before.",
    "set_appearance.rgb": "Colour as [r, g, b] integers 0 to 255; null keeps the colour.",
    "set_appearance.transparency": "Transparency from 0 (opaque) to 1 (clear); null keeps it.",
    "set_appearance.component": "Exact component instance name in the active assembly; null colours the whole document.",
    "set_material.name": "Exact material name, such as AISI 1020; for a custom density, the new material's name.",
    "set_material.database": "Path of one .sldmat file to search; empty searches every installed material database.",
    "set_material.density_kg_m3": "Density in kg/m3 for a custom material; null assigns an installed material.",
    "set_equations.equations": ("1 to 256 equations, each with a quoted left side such as \"Width\" = 40mm; a left "
                                "side may appear only once."),
    "delete_equation.equation": "Left-side name (quotes optional) or list index of the equation to delete.",

    # assembly.py
    "delete_mate.name": "Exact name of the mate feature.",
    "suppress_mate.name": "Exact name of the mate feature.",
    "delete_component.component": "Exact component instance name, such as bracket-1.",
    "check_printability.up": "Build direction: +x, -x, +y, -y, +z or -z.",
    "check_printability.overhang_deg": ("Overhang limit in degrees, strictly between 0 and 90; downward faces "
                                        "steeper than this are reported."),
    "check_printability.min_wall_mm": ("Minimum wall thickness in mm checked between opposed planar faces; null "
                                       "skips the wall check."),
    "insert_component.path": _NATIVE_FILE,
    "insert_component.x_mm": "Component origin X in assembly coordinates, in mm.",
    "insert_component.y_mm": "Component origin Y in assembly coordinates, in mm.",
    "insert_component.z_mm": "Component origin Z in assembly coordinates, in mm.",
    "insert_component.fixed": "true fixes the component, false floats it, null keeps the SOLIDWORKS default.",
    "replace_component.name": "Exact name of the component instance to replace.",
    "replace_component.path": _NATIVE_FILE,
    "replace_component.reattach_mates": "true reattaches the old instance's mates to the replacement.",
    "set_component_transform.name": "Exact name of a floating component instance.",
    "set_component_transform.x_mm": "Component origin X in assembly coordinates, in mm.",
    "set_component_transform.y_mm": "Component origin Y in assembly coordinates, in mm.",
    "set_component_transform.z_mm": "Component origin Z in assembly coordinates, in mm.",
    "set_component_transform.rx_deg": "Rotation about the assembly X axis in degrees, applied first.",
    "set_component_transform.ry_deg": "Rotation about the assembly Y axis in degrees, applied second.",
    "set_component_transform.rz_deg": "Rotation about the assembly Z axis in degrees, applied last.",
    "add_mate.comp_a": "Exact name of the first component instance.",
    "add_mate.face_a": "Face of comp_a in its own frame: an ID or #index from list_faces(component=comp_a), or a direction alias such as +z.",
    "add_mate.comp_b": "Exact name of the second component instance, different from comp_a.",
    "add_mate.face_b": "Face of comp_b in its own frame: an ID or #index from list_faces(component=comp_b), or a direction alias such as +z.",
    "add_mate.mate_type": "coincident, concentric, perpendicular, parallel, tangent, distance, angle or lock.",
    "add_mate.distance_mm": "Distance in mm for a distance mate, 0 or more.",
    "add_mate.angle_deg": "Angle in degrees for an angle mate.",
    "add_mate.flip": "true reverses the mate alignment.",
    "measure_distance.component_a": "Exact name of a part component instance.",
    "measure_distance.component_b": "Exact name of a second part component instance; or give point_mm or axis_mm.",
    "measure_distance.point_mm": "Target point [x, y, z] in mm in assembly coordinates.",
    "measure_distance.axis_mm": "Target infinite line through two points [[x, y, z], [x, y, z]] in mm.",
    "measure.a": ("Face or edge: an edge ID from list_edges, or a face reference (ID, #index, +x to -z, or "
                  "feature:<name>:<direction>)."),
    "measure.b": "Second face or edge to measure against, given like a; null measures a alone.",
    "bom.level": "parts counts every part at any depth; top counts first-level components only.",
    "bom.path": "Absolute .csv path to write; null writes no file; ~ and %VAR% are expanded.",
    "check_motion.dimension_name": "Exact driving dimension name to step through values.",
    "check_motion.distances": ("Distance checks at each sample: [component_a, component_b] pairs, or objects with "
                               "component_a, one of component_b, point_mm or axis_mm, and an optional min_mm."),

    # topology.py
    "list_faces.component": ("Component instance name; its faces are listed in its own frame. null lists the active "
                             "part or all assembly bodies."),
    "list_faces.fields": ("Row keys to return, such as id, surface, area_mm2, normal, center_mm, radius_mm, bounds; "
                          "null for all."),
    "list_edges.fields": ("Row keys to return, such as id, type, length_mm, ends_mm, midpoint_mm, direction, "
                          "radius_mm; null for all."),
    "list_edges.face": "Only edges of this face reference; null for all.",
    "list_edges.feature": "Only edges of faces made by this exact feature; null for all.",
    "list_edges.within_mm": "Only edges inside the box [[xmin, ymin, zmin], [xmax, ymax, zmax]] in mm; null for any.",
    "list_edges.min_length_mm": "Leave out edges shorter than this length in mm; null keeps all.",

    # mesh.py
    "slice_mesh.path": _MESH,
    "compare_with_mesh.path": _MESH,
    "compare_with_mesh.offset_mm": "Translation [x, y, z] in mm applied to the mesh before comparing; null for none.",
    "swept_region.component": "Exact name of the component whose swept space is sampled.",
    "swept_region.dimension": "Exact driving dimension name to step through values.",
    "swept_region.margin_mm": "Outward growth of each outline in mm, 0 or more.",
    "swept_region.tolerance_mm": "Requested sampling tolerance in mm, positive; it does not control SOLIDWORKS faceting.",
    "swept_region.frame": ("Frame of the outlines: null, world, assembly or model for assembly coordinates; object "
                           "for the component's own frame; or another component's name."),
}
