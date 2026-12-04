"""Flattening and Forming through the catalogue kernel and the shared fake NX."""

import pytest

from tests.kit import run
from tests.kit.objects import Collector, Feature, Object
from tests.unit.freeform.fakes import curve, face, flat, freeform_nx, made, sheet

TOOL = "nx_create_flattening_and_forming"
BUILDER = "FlatteningAndFormingBuilderEx"


class WireframeCollector(Collector):
    def SetAllowedWireframeType(self, wireframe_type):
        self.wireframe_type = wireframe_type


def flattening_nx():
    nx = freeform_nx()
    nx.nx.Features.FlatteningAndForming = Feature
    nx.part.Features.FreeformSurfaceCollection = nx.part.Features
    nx.part.ScCollectors.CreateCollector = WireframeCollector
    nx.part.ScRuleFactory.CreateRuleBaseCurveDumb = lambda curves: ("BaseCurveDumb", list(curves))
    make = nx.builder

    def builder(kind, *args):
        value = make(kind, *args)
        if kind == BUILDER:
            value.SourceFaces = Collector()
        return value

    nx.builder = builder
    source = face(nx, flat(), kind="cylinder")
    source.box = [0, 0, 0, 0, 40, 20]
    destination = nx._own(Object("CSYS"), "datum_csys")
    return nx, source, destination


@pytest.mark.parametrize(
    ("accuracy", "option"),
    [(None, None), ("coarse", "Coarse"), ("standard", "Standard"), ("fine", "Fine"),
     ("extra_fine", "ExtraFine")],
)  # fmt: skip
def test_flattening_returns_the_sheet_and_exact_bounds(accuracy, option):
    nx, source, destination = flattening_nx()
    body = sheet(nx, [90, -15, 0, 110, 15, 0])

    def commit(_builder):
        created = made(nx, "FLATTENING_AND_FORMING", [body])
        created.GetEntities = lambda: [body]
        return created

    nx.on_commit(BUILDER, commit)
    parameters = {
        "faces": [source.ref], "origin": [0, 10, 5], "direction": [0, 0, 2],
        "destination": destination.ref,
    }  # fmt: skip
    if accuracy is not None:
        parameters["accuracy"] = accuracy
    response = run(nx, TOOL, mode="flatten", parameters=parameters)
    assert response.ok, response
    builder = nx.last(BUILDER)
    assert builder.Type is nx.nx.Features.FlatteningAndFormingBuilderEx.Types.Calculation
    assert builder.SourceFaces.rules == [("FaceDumb", [source])]
    assert builder.DestinationCoordinateSystem is destination
    assert builder.SourceDirection.Vector.Z == 1
    if option is None:
        assert "Accuracy" not in vars(builder)
    else:
        assert builder.Accuracy is getattr(
            nx.nx.Features.FlatteningAndFormingBuilderEx.AccuracyOptions, option
        )
    assert response.data["bounds"] == {"min": [90, -15, 0], "max": [110, 15, 0]}
    assert nx.live_builders == 0


@pytest.mark.parametrize(
    ("origin", "direction", "field"),
    [([1, 0, 0], [0, 0, 1], "origin"), ([0, 10, 5], [0, 0, 0], "direction")],
)
def test_bad_flattening_origin_or_direction_leaves_no_builder(origin, direction, field):
    nx, source, destination = flattening_nx()
    response = run(nx, TOOL, mode="flatten", parameters={
        "faces": [source.ref], "origin": origin, "direction": direction,
        "destination": destination.ref,
    })  # fmt: skip
    assert response.error["field"] == f"/parameters/{field}", response
    assert response.mutation_outcome == "not_started"
    assert not nx.builders


@pytest.mark.parametrize("reverse", [True, False])
def test_reuse_returns_the_mapped_curve(reverse):
    nx, _source, _destination = flattening_nx()
    original = made(nx, "FLATTENING_AND_FORMING", [])
    mapping = nx.ref_of(original, "feature")
    profile = nx.sketch()
    line = curve(nx, [0, 0, 0], [10, 0, 0])
    profile.geometry.append(line)

    def commit(_builder):
        # NX exposes the wire body as well as the usable curve.
        wire = sheet(nx, [0, 0, 0, 0, 0, 0])
        created = made(nx, "FLATTENING_AND_FORMING", [wire])
        mapped = curve(nx, [0, 0, 0], [10, 0, 5])
        created.GetEntities = lambda: [wire, mapped]
        return created

    nx.on_commit(BUILDER, commit)
    response = run(nx, TOOL, mode="reuse", parameters={
        "flattening": mapping, "objects": [profile.ref], "reverse": reverse, "accuracy": "fine",
    })  # fmt: skip
    assert response.ok, response
    builder = nx.last(BUILDER)
    assert builder.Type is nx.nx.Features.FlatteningAndFormingBuilderEx.Types.Reuse
    assert builder.FlatteningFeature.Value is original
    assert builder.ReverseTransformation is reverse
    assert builder.Accuracy is nx.nx.Features.FlatteningAndFormingBuilderEx.AccuracyOptions.Fine
    [((collector,), _)] = builder.TransformationObjects.Add.calls
    assert collector.wireframe_type is nx.nx.ScCollectorAllowTypes.CurvesAndPoints
    assert collector.rules == [("BaseCurveDumb", [line])]
    assert len(response.data["curves"]) == 1
    assert response.data["bodies"] == []
    assert response.data["bounds"] is None
    assert nx.live_builders == 0
