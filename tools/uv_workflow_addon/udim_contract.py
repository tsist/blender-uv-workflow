"""Host-side validation for the C1 UV layout contract."""
import math
from .contract import fail


def normalize(spec, operation, names):
    inspect = operation == "inspect"
    packing = operation == "udim_pack"
    standalone = {"equalize_td": {"equalize", "reference"}, "auto_symmetry_stack": {"symmetry"},
                  "rectify": {"rectify", "rectify_method"}}
    allowed = {"layer"} if inspect else standalone.get(operation, set())
    if packing:
        allowed |= {"by", "faces_per_tile", "first_tile", "scale", "rotate", "equalize",
                    "reference", "symmetry", "rectify", "rectify_method"}
    if not isinstance(spec, dict) or set(spec) - allowed:
        fail("Invalid UDIM request fields")
    if inspect and (not isinstance(spec.get("layer"), str) or not spec["layer"]):
        fail("UDIM inspection requires an explicit UV layer")
    if not packing and operation not in standalone:
        return spec
    if packing:
        spec.setdefault("by", "OBJECT")
        spec.setdefault("first_tile", 1001)
        spec.setdefault("scale", True)
        spec.setdefault("rotate", True)
        if spec["by"] not in ("OBJECT", "MATERIAL", "FACE_BUDGET"):
            fail("udim.by must be OBJECT, MATERIAL, or FACE_BUDGET")
        if type(spec["first_tile"]) is not int or not 1001 <= spec["first_tile"] <= 1099:
            fail("udim.first_tile must be within 1001..1099")
        if spec["by"] == "FACE_BUDGET":
            if type(spec.get("faces_per_tile")) is not int or spec["faces_per_tile"] < 1:
                fail("FACE_BUDGET requires a positive faces_per_tile")
        elif "faces_per_tile" in spec:
            fail("faces_per_tile requires FACE_BUDGET")
        if any(type(spec[key]) is not bool for key in ("scale", "rotate")):
            fail("udim.scale and udim.rotate must be Boolean")
    mode = spec.get("equalize")
    if mode not in (None, "AREA_WEIGHTED", "REFERENCE", "TARGET"):
        fail("udim.equalize must be AREA_WEIGHTED, REFERENCE, or TARGET")
    if mode == "REFERENCE":
        ref = spec.get("reference")
        if (not isinstance(ref, dict) or set(ref) != {"object", "face"} or
                ref["object"] not in names or type(ref["face"]) is not int or ref["face"] < 0):
            fail("UDIM reference density requires object and face")
    elif "reference" in spec:
        fail("udim.reference requires REFERENCE")
    if operation == "auto_symmetry_stack":
        spec.setdefault("symmetry", {"axis": "X"})
    if "symmetry" in spec:
        mirror = spec["symmetry"]
        if not isinstance(mirror, dict) or set(mirror) - {"axis", "origin", "tolerance_m"}:
            fail("symmetry accepts axis, origin, and tolerance_m")
        if mirror.get("axis") not in ("X", "Y", "Z"):
            fail("symmetry.axis must be X, Y, or Z")
        mirror.setdefault("origin", 0.0)
        mirror.setdefault("tolerance_m", 1e-6)
        if any(type(mirror[k]) not in (int, float) or not math.isfinite(mirror[k])
               for k in ("origin", "tolerance_m")) or mirror["tolerance_m"] <= 0:
            fail("Invalid symmetry plane or world tolerance")
    if operation == "rectify":
        spec.setdefault("rectify", dict.fromkeys(names))
    if "rectify" in spec:
        selections = spec["rectify"]
        if not isinstance(selections, dict) or not selections or set(selections) - set(names):
            fail("Rectify selectors must name declared objects")
        for obj, faces in selections.items():
            if isinstance(faces, dict) and set(faces) <= {"active_face"}:
                face = faces.get("active_face")
                faces = None if face is None else [face]
            if faces is not None and (not isinstance(faces, list) or not faces
                  or any(type(face) is not int or face < 0 for face in faces)
                  or len(faces) != len(set(faces))):
                fail("Rectify accepts unique face indices, an active_face record or automatic selection")
            selections[obj] = faces
    if "rectify_method" in spec:
        if spec["rectify_method"] not in ("FOLLOW_ACTIVE_QUADS", "CONFORM_BOX"):
            fail("udim.rectify_method must be FOLLOW_ACTIVE_QUADS or CONFORM_BOX")
    return spec


def tile_offset(tile):
    offset = tile - 1001
    return offset % 10, offset // 10
