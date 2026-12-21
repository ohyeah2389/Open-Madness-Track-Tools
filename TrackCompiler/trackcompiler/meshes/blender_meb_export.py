"""
Extracts mesh data directly from Blender objects to write MEB files.
"""

import numpy as np
from pathlib import Path
from typing import Any, List, Tuple, Optional
from dataclasses import dataclass, field
from contextlib import contextmanager

try:
    import bpy  # type: ignore
    import bmesh  # type: ignore
    import mathutils  # type: ignore
    BLENDER_AVAILABLE = True
except ImportError:
    bpy: Any = None
    bmesh: Any = None
    mathutils: Any = None
    BLENDER_AVAILABLE = False

from .meb_writer import BoundingInfo, write_meb_file
from ..utils import effective_materials_for_object, sanitize

# Combined meshes join Color Attributes by name, type, and domain.
_JOIN_COLOR_NAME = "Attribute"


def read_mesh_loop_colors(mesh) -> np.ndarray:
    """Returns sRGB colors, per-loop, from the first Color Attribute in the list.

    POINT attributes are expanded onto loops; missing color data falls back to being opaque white.
    """
    loop_count = len(mesh.loops)
    white = np.ones((loop_count, 4), dtype=np.float32)
    color_attributes = getattr(mesh, "color_attributes", None)
    if not color_attributes:
        return white

    attr = color_attributes[0]
    count = len(attr.data)
    if count == 0:
        return white

    buf = np.empty(count * 4, dtype=np.float32)
    attr.data.foreach_get("color_srgb", buf)
    colors = np.clip(buf.reshape(-1, 4), 0.0, 1.0)

    if attr.domain == "POINT":
        if count != len(mesh.vertices):
            return white
        loop_vertex_index = np.empty(loop_count, dtype=np.int32)
        mesh.loops.foreach_get("vertex_index", loop_vertex_index)
        return colors[loop_vertex_index]

    if count != loop_count:
        return white
    return colors


def convert_mesh_colors_for_join(mesh) -> None:
    """Rewrite color data to one BYTE_COLOR Face Corner layer so bmesh joins keep it."""
    if not getattr(mesh, "color_attributes", None):
        return

    loop_colors = read_mesh_loop_colors(mesh)
    while mesh.color_attributes:
        mesh.color_attributes.remove(mesh.color_attributes[0])
    dest = mesh.color_attributes.new(_JOIN_COLOR_NAME, "BYTE_COLOR", "CORNER")
    dest.data.foreach_set("color_srgb", np.ascontiguousarray(loop_colors.reshape(-1)))


@contextmanager
def _skip_viewport_disabled_modifiers(obj):
    overrides = []
    for modifier in getattr(obj, "modifiers", []):
        if (not getattr(modifier, "show_viewport", True)) and getattr(modifier, "show_render", False):
            overrides.append((modifier, modifier.show_render))
            modifier.show_render = False
    try:
        yield
    finally:
        for modifier, show_render in overrides:
            try:
                modifier.show_render = show_render
            except ReferenceError:
                pass


@dataclass
class MeshExportOptions:
    """Options for MEB mesh export."""

    # Material settings
    material_dir: str = "tracks/trackname"
    disable_materials: bool = False

    # Coordinate system
    flip_coordinates: bool = False
    vertex_transform_mode: str = "SCALE_ONLY"
    bake_matrix: Any = None

    # UV maps (indices into the mesh's UV layers)
    uv_map_indices: List[int] = field(default_factory=list)
    skip_uv_compression: bool = False

    # Tangent space
    generate_tangent_space: bool = False

    # Special sections
    bodywork_data: bool = False
    w_sections: List[Tuple[int, int]] = field(default_factory=list)


def extract_mesh_data_from_blender(
    obj,
    options: MeshExportOptions,
    log_prefix: str = "",
) -> Tuple[np.ndarray, np.ndarray, np.ndarray, List[Tuple[int, np.ndarray]],
           List[str], List[np.ndarray], List[np.ndarray],
           Optional[np.ndarray], Optional[np.ndarray], List[str]]:
    """Extract mesh data from a Blender object.

    Args:
        obj: Blender mesh object
        options: Export options
        log_prefix: Optional mesh label used to prefix log output

    Returns:
        Tuple of:
        - vertices (Nx3)
        - normals (Nx3)
        - colors (Nx4, RGBA)
        - uv_layers (list of (index, Nx2 array) tuples)
        - material_names (list of strings)
        - indices_by_material (list of index arrays)
        - vertices_by_material (list of vertex arrays for bounds calculation)
        - tangents (optional Nx3)
        - bitangents (optional Nx3)
        - repair_notes (list of mesh repair warning strings)
    """

    if not BLENDER_AVAILABLE:
        raise RuntimeError("Blender is not available")

    def _log(message: str):
        if log_prefix:
            print(f"[{log_prefix}] {message}")
        else:
            print(message)

    # Ensure we're working with a mesh
    if obj.type != 'MESH':
        raise ValueError(f"Object {obj.name} is not a mesh")

    # Get mesh with modifiers applied, honoring viewport-disabled modifiers.
    with _skip_viewport_disabled_modifiers(obj):
        eval_obj = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        eval_mesh = eval_obj.to_mesh()

    try:
        # Control how object transforms are baked into exported vertices.
        if options.bake_matrix is not None:
            eval_mesh.transform(options.bake_matrix)
        elif options.vertex_transform_mode == "WORLD":
            eval_mesh.transform(obj.matrix_world)
        elif options.vertex_transform_mode == "NONE":
            pass
        else:
            # Default: apply only scale (rotation/location stay in SGX transform).
            scale_matrix = mathutils.Matrix.Diagonal(obj.matrix_world.to_scale()).to_4x4()
            eval_mesh.transform(scale_matrix)

        # Use Blender's cached loop triangles instead of always triangulating with bmesh.
        eval_mesh.calc_loop_triangles()

        # Calculate tangents if needed.
        # Some evaluated meshes still contain n-gons; calc_tangents can fail on those.
        # Triangulate first when n-gons are detected to avoid the exception path.
        if options.generate_tangent_space and len(eval_mesh.uv_layers) > 0:
            has_ngons = any(poly.loop_total > 4 for poly in eval_mesh.polygons)
            if has_ngons:
                _log(f"Warning: Tangent calc needs tris/quads on {obj.name}; triangulating fallback...")
                bm = bmesh.new()
                bm.from_mesh(eval_mesh)
                bmesh.ops.triangulate(bm, faces=bm.faces)
                bm.to_mesh(eval_mesh)
                bm.free()
                eval_mesh.calc_loop_triangles()

            try:
                eval_mesh.calc_tangents()
            except RuntimeError as e:
                if "Tangentspace can only be computed for tris/quads" not in str(e) and \
                   "Tangent space can only be computed for tris/quads" not in str(e):
                    raise
                bm = bmesh.new()
                bm.from_mesh(eval_mesh)
                bmesh.ops.triangulate(bm, faces=bm.faces)
                bm.to_mesh(eval_mesh)
                bm.free()
                eval_mesh.calc_loop_triangles()
                eval_mesh.calc_tangents()

        # Determine which UV layers to export
        # NOTE: Can have duplicates! e.g. [0, 1, 0, 1] means write UV0, UV1, UV0 again, UV1 again
        uv_indices_to_export = []
        if options.uv_map_indices:
            uv_indices_to_export = [idx for idx in options.uv_map_indices if idx < len(eval_mesh.uv_layers)]
        elif len(eval_mesh.uv_layers) > 0:
            # Auto: use first UV layer
            uv_indices_to_export = [0]

        # Build a set of unique source UV layers we need to read
        unique_source_uv_indices = sorted(set(uv_indices_to_export))

        # Track indices by material
        material_names = []
        indices_by_material = []
        vertices_by_material = []

        # Get material names from effective object slots so OBJECT-linked materials export correctly.
        effective_materials = effective_materials_for_object(obj, eval_mesh.materials)
        if effective_materials:
            for mat in effective_materials:
                if mat:
                    material_names.append(sanitize(mat.name))
                else:
                    material_names.append("DefaultMaterial")
        else:
            material_names.append("DefaultMaterial")

        # Flatten triangle loop/material references once.
        tri_count = len(eval_mesh.loop_triangles)
        tri_loop_indices = np.empty((tri_count, 3), dtype=np.int32)
        tri_material_indices = np.empty(tri_count, dtype=np.int32)
        for tri_idx, tri in enumerate(eval_mesh.loop_triangles):
            tri_loop_indices[tri_idx] = tri.loops
            mat_idx = tri.material_index
            tri_material_indices[tri_idx] = mat_idx if mat_idx < len(material_names) else 0

        # Pull loop->vertex and vertex positions once so we can detect degenerates
        # in the source triangulation before building export buffers.
        loop_vertex_index_all = np.empty(len(eval_mesh.loops), dtype=np.int32)
        eval_mesh.loops.foreach_get("vertex_index", loop_vertex_index_all)
        vertex_co_all = np.empty(len(eval_mesh.vertices) * 3, dtype=np.float32)
        eval_mesh.vertices.foreach_get("co", vertex_co_all)
        vertex_co_all = vertex_co_all.reshape(-1, 3)

        repair_notes = []
        if tri_count:
            tri_vertex_indices = loop_vertex_index_all[tri_loop_indices]
            repeated_index_tris = (
                (tri_vertex_indices[:, 0] == tri_vertex_indices[:, 1]) |
                (tri_vertex_indices[:, 1] == tri_vertex_indices[:, 2]) |
                (tri_vertex_indices[:, 0] == tri_vertex_indices[:, 2])
            )
            tri_vertices = vertex_co_all[tri_vertex_indices]
            tri_areas = np.linalg.norm(
                np.cross(
                    tri_vertices[:, 1] - tri_vertices[:, 0],
                    tri_vertices[:, 2] - tri_vertices[:, 0],
                ),
                axis=1,
            )
            zero_area_tris = tri_areas <= 1e-10
            degenerate_mask = repeated_index_tris | zero_area_tris
        else:
            degenerate_mask = np.zeros(0, dtype=bool)

        if np.any(degenerate_mask):
            kept_mask = ~degenerate_mask
            degenerate_total = int(np.count_nonzero(degenerate_mask))
            _log(
                f"Warning: {obj.name} original mesh has {degenerate_total} degenerate triangle(s); "
                "repairing by removing them for export"
            )
            repaired_material_indices = tri_material_indices[degenerate_mask]
            if len(repaired_material_indices):
                unique_mat_indices, counts = np.unique(repaired_material_indices, return_counts=True)
                for mat_idx, count in zip(unique_mat_indices, counts):
                    mat_name = sanitize(material_names[int(mat_idx)]) if int(mat_idx) < len(material_names) else "DefaultMaterial"
                    note = (
                        f"{mat_name}: original mesh had {int(count)} degenerate triangle(s); "
                        "removed during export repair"
                    )
                    repair_notes.append(note)
                    _log(f"  - {note}")

            tri_loop_indices = tri_loop_indices[kept_mask]
            tri_material_indices = tri_material_indices[kept_mask]

        loop_indices = tri_loop_indices.reshape(-1)
        material_per_loop = np.repeat(tri_material_indices, 3)

        # Gather positions from vertices via loop->vertex indirection.
        vertex_index_per_loop = loop_vertex_index_all[loop_indices]
        loop_positions = vertex_co_all[vertex_index_per_loop]

        # Loop normals.
        loop_normals_all = np.empty(len(eval_mesh.loops) * 3, dtype=np.float32)
        eval_mesh.loops.foreach_get("normal", loop_normals_all)
        loop_normals_all = loop_normals_all.reshape(-1, 3)
        loop_normals = loop_normals_all[loop_indices]

        # Loop colors (RGBA, sRGB) from the first Color Attribute.
        loop_colors = read_mesh_loop_colors(eval_mesh)[loop_indices].copy()

        # Gather UV layers once per source layer.
        source_uv_per_loop = {}
        for uv_idx in unique_source_uv_indices:
            uv_data_all = np.empty(len(eval_mesh.loops) * 2, dtype=np.float32)
            eval_mesh.uv_layers[uv_idx].data.foreach_get("uv", uv_data_all)
            uv_data_all = uv_data_all.reshape(-1, 2)
            source_uv_per_loop[uv_idx] = uv_data_all[loop_indices]

        # Tangents/bitangents (optional).
        tangents_loop = None
        bitangents_loop = None
        if options.generate_tangent_space and len(eval_mesh.uv_layers) > 0:
            tangents_all = np.empty(len(eval_mesh.loops) * 3, dtype=np.float32)
            bitangents_all = np.empty(len(eval_mesh.loops) * 3, dtype=np.float32)
            eval_mesh.loops.foreach_get("tangent", tangents_all)
            eval_mesh.loops.foreach_get("bitangent", bitangents_all)
            tangents_loop = tangents_all.reshape(-1, 3)[loop_indices]
            bitangents_loop = bitangents_all.reshape(-1, 3)[loop_indices]

        # Build dedup key columns exactly matching exported attributes.
        key_columns = [loop_positions, loop_normals, loop_colors]
        for uv_idx in uv_indices_to_export:
            key_columns.append(source_uv_per_loop[uv_idx])
        if tangents_loop is not None and bitangents_loop is not None:
            key_columns.append(tangents_loop)
            key_columns.append(bitangents_loop)
        dedup_key = np.ascontiguousarray(np.concatenate(key_columns, axis=1))

        # Deduplicate in NumPy/C instead of Python dict + tuple creation.
        _, unique_idx, inverse = np.unique(
            dedup_key, axis=0, return_index=True, return_inverse=True
        )

        vertices = loop_positions[unique_idx].astype(np.float32, copy=False)
        normals = loop_normals[unique_idx].astype(np.float32, copy=False)
        colors = loop_colors[unique_idx].astype(np.float32, copy=False)

        tangents_array = (
            tangents_loop[unique_idx].astype(np.float32, copy=False)
            if tangents_loop is not None
            else None
        )
        bitangents_array = (
            bitangents_loop[unique_idx].astype(np.float32, copy=False)
            if bitangents_loop is not None
            else None
        )

        unique_uv_data = {
            uv_idx: source_uv_per_loop[uv_idx][unique_idx].astype(np.float32, copy=False)
            for uv_idx in unique_source_uv_indices
        }

        non_empty_material_names = []
        non_empty_indices_by_material = []
        non_empty_vertices_by_material = []
        for mat_idx, mat_name in enumerate(material_names):
            mat_loop_indices = inverse[material_per_loop == mat_idx].astype(np.uint16, copy=False)
            if len(mat_loop_indices) == 0:
                continue
            non_empty_material_names.append(mat_name)
            non_empty_indices_by_material.append(mat_loop_indices)
            unique_vertex_indices = np.unique(mat_loop_indices)
            non_empty_vertices_by_material.append(vertices[unique_vertex_indices])

        if len(non_empty_material_names) != len(material_names):
            _log(f"Dropped {len(material_names) - len(non_empty_material_names)} material slot(s) with zero triangles")
        material_names = non_empty_material_names
        indices_by_material = non_empty_indices_by_material
        vertices_by_material = non_empty_vertices_by_material

        # Build UV layer list WITH DUPLICATES as specified in uv_indices_to_export
        # Each entry references the appropriate source UV data (may reference same data multiple times)
        uv_layers = []
        for slot_idx, source_uv_idx in enumerate(uv_indices_to_export):
            uv_array = np.array(unique_uv_data[source_uv_idx], dtype=np.float32)
            # Store as (slot_index, uv_array) - slot_index determines which UV section header to use
            uv_layers.append((slot_idx, uv_array))

        _log(f"Deduplicated {len(vertices)} unique vertices from {len(loop_indices)} loops")
        _log(
            "Export options: "
            f"tangent_space={options.generate_tangent_space}, bodywork={options.bodywork_data}, "
            f"UV slots={len(uv_layers)} (source layers: {uv_indices_to_export})"
        )
        _log(f"Returning tangents: {tangents_array is not None}, bitangents: {bitangents_array is not None}")

        return (
            vertices,
            normals,
            colors,
            uv_layers,
            material_names,
            indices_by_material,
            vertices_by_material,
            tangents_array,
            bitangents_array,
            repair_notes
        )

    finally:
        # Clean up evaluated mesh
        eval_obj.to_mesh_clear()


def export_object_to_meb(
    obj,
    output_path: Path,
    mesh_name: Optional[str] = None,
    options: Optional[MeshExportOptions] = None,
    uppercase_name: bool = True,
) -> BoundingInfo:
    """Export a Blender mesh object to MEB format.

    Args:
        obj: Blender mesh object to export
        output_path: Output MEB file path
        mesh_name: Optional mesh name (defaults to object name)
        options: Export options (defaults to basic export)

    Returns:
        BoundingInfo object with sphere and AABB data
    """
    if options is None:
        options = MeshExportOptions()

    if mesh_name is None:
        mesh_name = obj.name
    mesh_name = str(mesh_name)

    # Extract mesh data from Blender
    (
        vertices,
        normals,
        colors,
        uv_layers,
        material_names,
        indices_by_material,
        vertices_by_material,
        tangents,
        bitangents,
        _repair_notes,
    ) = extract_mesh_data_from_blender(obj, options)

    # Validate vertex count (MEB uses 16-bit indices)
    if len(vertices) > 65535:
        raise ValueError(
            f"Mesh {obj.name} has {len(vertices)} unique vertices, exceeding the MEB format limit of 65535 vertices. This mesh cannot be exported."
        )

    # Write MEB file
    from ..settings.meb_export_settings import culling_sphere_radius_override
    bounds = write_meb_file(
        output_path=output_path,
        mesh_name=mesh_name,
        vertices=vertices,
        normals=normals,
        colors=colors,
        uv_layers=uv_layers,
        materials=material_names,
        indices_by_material=indices_by_material,
        vertices_by_material=vertices_by_material,
        tangents=tangents,
        bitangents=bitangents,
        flip_coordinates=options.flip_coordinates,
        material_dir=options.material_dir,
        disable_materials=options.disable_materials,
        bodywork_data=options.bodywork_data,
        w_sections=options.w_sections,
        uppercase_name=uppercase_name,
        sphere_radius_override=culling_sphere_radius_override(obj),
    )

    return bounds
