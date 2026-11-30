import base64
import struct

from research_diagrams import _encode_mesh, _mesh_integrity, _renderable_shape


def test_valid_u16_mesh_is_renderable():
    shape = {"kind": "implicit_surface", **_encode_mesh([0.0] * 9, [0, 1, 2])}
    assert shape["indexType"] == "u16"
    assert _mesh_integrity(shape)
    assert _renderable_shape(shape, "geometry3d")


def test_valid_u32_mesh_is_renderable():
    # The largest index requires u32, even though the mesh has one triangle.
    positions = [0.0, 0.0, 0.0] * 65537
    shape = {"kind": "implicit_surface", **_encode_mesh(positions, [0, 1, 65536])}
    assert shape["indexType"] == "u32"
    assert _mesh_integrity(shape)
    assert _renderable_shape(shape, "geometry3d")


def test_u32_index_payload_with_inconsistent_count_is_rejected():
    shape = {
        "positions_b64": base64.b64encode(struct.pack("<9f", *([0.0] * 9))).decode(),
        "indices_b64": base64.b64encode(struct.pack("<3I", 0, 1, 2)).decode(),
        "vertexCount": 3,
        "indexCount": 6,
        "indexType": "u32",
    }
    assert not _mesh_integrity(shape)


def test_out_of_bounds_u32_index_is_rejected():
    shape = {
        "positions_b64": base64.b64encode(struct.pack("<9f", *([0.0] * 9))).decode(),
        "indices_b64": base64.b64encode(struct.pack("<3I", 0, 1, 3)).decode(),
        "vertexCount": 3,
        "indexCount": 3,
        "indexType": "u32",
    }
    assert not _mesh_integrity(shape)
