"""NX Flattening and Forming: calculate a surface map or reuse it in either direction."""

from __future__ import annotations

from typing import Annotated, Literal, TypedDict

from nx_mcp.core.catalogue import tool
from nx_mcp.core.errors import fail, native
from nx_mcp.core.tx import Tx
from nx_mcp.core.types import (
    ByVariant,
    Doc,
    FaceRef,
    FeatureRef,
    Items,
    Json,
    Point3,
    RefTo,
    Vec3,
    forbid_extra,
)
from nx_mcp.domains.freeform import common
from nx_mcp.kit import builders, curve, geom, licenses, readback, result, select, sketch, units

_MODE = Literal["flatten", "reuse"]
_LICENSE = ("studio_free_form",)
_CURVE_KINDS = ("curve", "edge")
_OBJECT_KINDS = (*_CURVE_KINDS, "sketch")
_OBJECT_LIMIT = 100
_ACCURACY = {"coarse": "Coarse", "standard": "Standard", "fine": "Fine", "extra_fine": "ExtraFine"}


class _AccuracyOption(TypedDict, total=False):
    accuracy: Annotated[
        Literal["coarse", "standard", "fine", "extra_fine"],
        Doc("NX accuracy. Omit to use NX's default (standard)."),
    ]


class _Flatten(_AccuracyOption):
    faces: Annotated[list[FaceRef], Items(1, 100), Doc("Connected source faces")]
    origin: Annotated[Point3, Doc("Point on a source face in part coordinates")]
    direction: Annotated[Vec3, Doc("Tangent direction for the flat X axis")]
    destination: Annotated[str, RefTo("datum_csys", doc="Datum CSYS defining the flat XY plane")]


class _ReuseInput(TypedDict):
    flattening: Annotated[FeatureRef, Doc("Feature returned by the flatten mode")]
    objects: Annotated[list[Annotated[str, RefTo(*_OBJECT_KINDS)]], Items(1, _OBJECT_LIMIT)]


class _Reuse(_ReuseInput, _AccuracyOption, total=False):
    reverse: Annotated[bool, Doc("True: flat to curved (default). False: curved to flat")]


forbid_extra(_Flatten, _Reuse)
_Parameters = Annotated[
    dict,
    Json(max_keys=5),
    ByVariant("mode", {"flatten": _Flatten, "reuse": _Reuse}),
    Doc("See nx_get_tool_schemas(tool#flatten or tool#reuse)"),
]


class FlatteningData(TypedDict):
    feature: result.Row
    bodies: list[result.Row]
    curves: list[result.Row]
    bounds: common.Bounds | None  # of the flattened bodies, in work-part coordinates


def _transformation_objects(tx, refs):
    objects = {}
    for i, ref in enumerate(refs):
        field = f"/parameters/objects/{i}"
        obj = select.one(tx, ref, *_OBJECT_KINDS, field=field)
        items = sketch.geometry(obj) if tx.kind_of(obj) == "sketch" else [obj]
        usable = [item for item in items if tx.kind_of(item) in _CURVE_KINDS]
        if not usable:
            fail("NX_WRONG_GEOMETRY", "The sketch contains no curves", field=field)
        for item in usable:
            tag = int(item.Tag)
            if tag in objects:
                fail("NX_INVALID_ARGUMENT", "Geometry is selected more than once", field=field)
            objects[tag] = item
        if len(objects) > _OBJECT_LIMIT:
            fail("NX_TOO_MANY_OBJECTS", f"Select at most {_OBJECT_LIMIT} curves and edges",
                 field="/parameters/objects")  # fmt: skip
    return list(objects.values())


@tool(
    effect="model",
    label="Flattening and Forming",
    summary={"flatten": "Flatten curved faces", "reuse": "Reuse a flattening map"},
    keywords=("flattening calculation", "forming and reuse", "flatten surface", "unwrap surface"),
    requires=("work_part", "no_active_sketch"),
    variants="mode",
    cost="heavy",
    example={
        "mode": "flatten",
        "parameters": {
            "faces": ["fc:1"],
            "origin": [10, 0, 0],
            "direction": [0, 0, 1],
            "destination": "d:2",
        },
    },  # fmt: skip
)
def nx_create_flattening_and_forming(
    tx: Tx, *, mode: _MODE, parameters: _Parameters
) -> FlatteningData:
    """Flatten curved faces into a datum CSYS's XY plane. Forming and Reuse maps curves,
    edges or sketch curves with an existing flattening feature, from flat to curved
    by default. Flatten returns a sheet and its bounds. Reuse returns the mapped curves.
    Use nx_get_tool_schemas with #flatten or #reuse for the parameters."""
    p = parameters
    if mode == "flatten":
        direction = geom.unit(p["direction"], "/parameters/direction")
        origin = p["origin"]
        with tx.checks():
            faces = select.faces(tx, p["faces"], "/parameters/faces")
            destination = select.one(tx, p["destination"], "datum_csys",
                                     field="/parameters/destination")  # fmt: skip
            gap = min(curve.point_distance(tx, face, origin)[0] for face in faces)
            if gap > units.part_tolerance(tx):
                fail("NX_WRONG_GEOMETRY", "The origin must lie on a source face",
                     field="/parameters/origin", details={"gap": gap})  # fmt: skip
    else:
        with tx.checks():
            mapping = select.one(tx, p["flattening"], "feature", field="/parameters/flattening")
            feature_type = builders.first(tx.nx.Features, "FlatteningAndForming")
            if not isinstance(mapping, feature_type):
                fail("NX_WRONG_KIND", "Select a Flattening and Forming feature",
                     field="/parameters/flattening")  # fmt: skip
            objects = _transformation_objects(tx, p["objects"])

    features = tx.nx.Features
    builder_type = builders.first(features, "FlatteningAndFormingBuilderEx")
    collection = builders.first(tx.part.Features, "FreeformSurfaceCollection")
    create = builders.first(collection, "CreateFlatteningAndFormingBuilderEx")
    accuracy = None
    with licenses.attempt(tx, _LICENSE), builders.build(tx, create, None) as b:
        if "accuracy" in p:
            options = builders.first(builder_type, "AccuracyOptions")
            accuracy = builders.first(options, _ACCURACY[p["accuracy"]])
            b.Accuracy = accuracy
        if mode == "flatten":
            b.Type = builder_type.Types.Calculation
            builders.fill(tx, b.SourceFaces, faces, "Face")
            b.SourceOrigin = builders.point(tx, origin)
            b.SourceDirection = builders.direction(tx, direction, origin, "/parameters/direction")
            b.DestinationCoordinateSystem = destination
        else:
            b.Type = builder_type.Types.Reuse
            b.ReverseTransformation = p.get("reverse", True)
            b.FlatteningFeature.Value = mapping
            # NX accepts raw curves in the list but ignores them at commit (800094).
            # The journal records a wireframe collector as the transformation object.
            collector = tx.part.ScCollectors.CreateCollector()
            collector.SetAllowedWireframeType(tx.nx.ScCollectorAllowTypes.CurvesAndPoints)
            rule = tx.part.ScRuleFactory.CreateRuleBaseCurveDumb(objects)
            collector.ReplaceRules([rule], False)
            readback.expect(b.TransformationObjects.Add(collector), "objects",
                            "NX rejected the transformation collector")  # fmt: skip
        if accuracy is not None:
            readback.expect(b.Accuracy == accuracy, "accuracy", "NX kept another accuracy option")
        feature = b.commit()

    with native():
        bodies = common.feature_bodies(feature) if mode == "flatten" else []
        # NX gives curve-only features an internal wire body with no usable bounds.
        entities = list(feature.GetEntities() or []) if mode == "reuse" else []
    curves = [obj for obj in entities if tx.kind_of(obj) == "curve"]
    if mode == "flatten":
        readback.expect(bool(bodies) and all(common.is_sheet(body) for body in bodies),
                        "bodies", "NX built no flattened sheet")  # fmt: skip
    else:
        readback.expect(bool(curves), "objects", "NX built no mapped curves")
    return {
        "feature": tx.ref(feature, kind="feature"),
        "bodies": [tx.ref(body, kind="body") for body in bodies],
        "curves": [tx.ref(obj, kind="curve") for obj in curves],
        "bounds": common.bounds(tx, bodies) if bodies else None,
    }
