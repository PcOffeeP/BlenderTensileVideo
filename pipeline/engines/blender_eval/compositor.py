"""Blender 5.2 compositor. Trigger the degradation after the shared clean first frame."""

import bpy


def defocus(scene):
    group = bpy.data.node_groups.new("Eval defocus", "CompositorNodeTree")
    scene.compositing_node_group = group
    group.interface.new_socket(name="Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    source = group.nodes.new("CompositorNodeRLayers")
    source.scene = scene
    blur = group.nodes.new("CompositorNodeBlur")
    output = group.nodes.new("NodeGroupOutput")
    group.links.new(source.outputs["Image"], blur.inputs["Image"])
    group.links.new(blur.outputs["Image"], output.inputs["Image"])
    return blur.inputs["Size"]
