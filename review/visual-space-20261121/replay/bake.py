"""Run in Blender. Bake actual evaluated vertices from a new, isolated Scene for each case."""
import hashlib, json, sys
from pathlib import Path
import bpy
import numpy as np
from mathutils import Vector
from model import CASES, FPS, FRAMES, GRIP, END, HERE, hardware, specimen, pose, rgb

def mesh_obj(scene,name,surface):
    v,faces,col,gloss=surface[:4]
    me=bpy.data.meshes.new(name)
    me.vertices.add(len(v));me.vertices.foreach_set('co',np.asarray(v,'f').ravel())
    me.loops.add(faces.size);me.loops.foreach_set('vertex_index',faces.ravel())
    me.polygons.add(len(faces));me.polygons.foreach_set('loop_start',np.arange(0,faces.size,3,dtype='i'))
    me.update(calc_edges=True)
    attr=me.color_attributes.new(name='SurfaceColor',type='FLOAT_COLOR',domain='POINT')
    rgba=np.c_[np.clip(col/255.,0,1)**2.2,np.ones(len(v))].astype('f');attr.data.foreach_set('color',rgba.ravel())
    mat=bpy.data.materials.new(name);mat.use_nodes=True
    nodes=mat.node_tree.nodes;nodes.clear();shader=nodes.new('ShaderNodeBsdfPrincipled')
    output=nodes.new('ShaderNodeOutputMaterial');mat.node_tree.links.new(shader.outputs['BSDF'],output.inputs['Surface'])
    color=nodes.new('ShaderNodeVertexColor');color.layer_name='SurfaceColor';mat.node_tree.links.new(color.outputs['Color'],shader.inputs['Base Color'])
    shader.inputs['Metallic'].default_value=.55 if 'jaw' in name else float(np.mean(gloss))*.52
    shader.inputs['Roughness'].default_value=.35
    me.materials.append(mat);obj=bpy.data.objects.new(name,me);scene.collection.objects.link(obj)
    return obj

def bake(cid):
    c=CASES[cid];out=HERE.parent/'cache'/cid;out.mkdir(parents=True,exist_ok=True)
    scene=bpy.data.scenes.new('Tensile.'+cid)
    window=bpy.context.window;prior=window.scene
    try:
        window.scene=scene
        scene.frame_start=0;scene.frame_end=FRAMES-1;scene.render.fps=FPS
        base=specimen(c);v,tri,col,gloss,side=base
        obj=mesh_obj(scene,'specimen.'+cid,base);obj.shape_key_add(name='Basis')
        fixtures=[]
        for name,k in [('lower',-1),('upper',1)]:
            surface=hardware(c,k);grip=mesh_obj(scene,name+'.jaw.'+cid,surface);fixtures.append(grip)
            np.savez(out/(name+'.npz'),verts=surface[0],faces=surface[1],colors=surface[2],gloss=surface[3])
        camera_data=bpy.data.cameras.new(cid);cam=bpy.data.objects.new('Camera',camera_data);scene.collection.objects.link(cam)
        eye=np.array([.24 if c['jaw']!='collet' else -.21,-1,.12])
        if c['behavior']=='brittle':eye=np.array([.12,-1.,0.])
        eye/=np.linalg.norm(eye)
        up=np.array([0.,0.,1.]);right=np.cross(up,eye);right/=np.linalg.norm(right);up=np.cross(eye,right)
        if c['axis']=='horizontal':right,up=up,-right
        center=np.array([0,0,.54 if c['behavior'] in ('elastic','neck') else .07])
        cam.location=Vector(center+eye*15)
        from mathutils import Matrix
        cam.rotation_euler=Matrix(np.stack([right,up,eye]).T.tolist()).to_euler()
        scene.camera=cam;camera_data.type='ORTHO';camera_data.ortho_scale=8.25 if c['behavior']=='elastic' else 7.60
        scene.render.resolution_x=scene.render.resolution_y=900;scene.render.resolution_percentage=100
        for i,xyz in enumerate([(-4,-6,5),(5,-3,1),(-2,3,2)]):
            ld=bpy.data.lights.new(cid+'.softbox','AREA');ld.energy=[650,350,450][i];ld.shape='DISK';ld.size=[5,4,3][i]
            lo=bpy.data.objects.new('Softbox',ld);scene.collection.objects.link(lo);lo.location=xyz;lo.rotation_euler=(-lo.location).to_track_quat('-Z','Y').to_euler()
        event=c['t']*FPS
        last=event+13 if c['behavior']=='elastic' else event
        times=sorted(set([0,10,*range(16,event-1,8),event-1,event,*range(event+2,last,2),last,FRAMES-1]))
        # Absolute shape keys use linear interpolation in evaluation time between nearby sampled states.
        keys=obj.data.shape_keys;keys.use_relative=False
        for idx,f in enumerate(times):
            w,lift=pose(c,v,side,f)
            key=keys.key_blocks[0] if idx==0 else obj.shape_key_add(name='frame_'+str(f))
            key.interpolation='KEY_LINEAR';key.data.foreach_set('co',np.asarray(w,'f').ravel())
            keys.eval_time=key.frame;keys.keyframe_insert(data_path='eval_time',frame=f)
            fixtures[1].location.z=lift;fixtures[1].keyframe_insert(data_path='location',frame=f)
        for animation in [keys.animation_data,fixtures[1].animation_data]:
            act=animation.action
            for layer in act.layers:
                for strip in layer.strips:
                    bag=strip.channelbag(animation.action_slot)
                    for curve in bag.fcurves:
                        for point in curve.keyframe_points:point.interpolation='LINEAR'
        scene.render.engine='BLENDER_WORKBENCH'
        sh=scene.display.shading;sh.light='STUDIO';sh.color_type='VERTEX';sh.show_shadows=True;sh.show_cavity=True;sh.cavity_type='WORLD';sh.cavity_ridge_factor=.7;sh.cavity_valley_factor=.65
        sh.background_type='WORLD';scworld=bpy.data.worlds.new('Backdrop.'+cid)
        backdrop={'cream':(.46,.44,.39),'green':(.29,.39,.38),'slate':(.14,.19,.23)}
        scworld.color=backdrop[c['frame']];scene.world=scworld
        scene.view_settings.view_transform='Standard';scene.view_settings.exposure=.24
        scene.display.render_aa='8';scene.render.image_settings.file_format='PNG';scene.render.image_settings.color_mode='RGB';scene.render.image_settings.compression=12
        scene.frame_set(0)
        bpy.data.libraries.write(str(out/(cid+'.blend')),{scene},compress=True)
        fitted=np.lib.format.open_memmap(out/'evaluated.npy',mode='w+',dtype='float32',shape=(last+1,len(v),3))
        lifts=[];gaps=[];contact=[];stretch=[];areas=[];volume=[]
        z=v[:,2];lo=np.isclose(z,-END);hi=np.isclose(z,END)
        near=np.isclose(z,c['z']);low_seam=near&(side<0);high_seam=near&(side>0)
        # Both halves share all seam positions. Match rounded material coordinates to deduplicate face vertices.
        def indices(mask):
            out={}
            for i in np.flatnonzero(mask):out[tuple(np.round(v[i,:2],6))]=i
            return out
        left=indices(low_seam);rightmap=indices(high_seam);assert left.keys()==rightmap.keys()
        a=list(left.values());b=[rightmap[q] for q in left]
        stations=np.unique(z)
        init,_=pose(c,v,side,0)
        # Gauge and initial complete section refer to the same material stations in all poses.
        unique_station=[np.flatnonzero(z==s) for s in stations]
        initial_size=np.array([np.ptp(v[ids,:2],axis=0) for ids in unique_station])
        weights=np.prod(initial_size,axis=1)
        weights*=(np.pi/4 if c['section']=='round' else 1-(.19 if c['section']=='square' else .045)**2/2)
        gauge=np.where(abs(stations)<1.0)[0][[0,-1]]
        pre=None
        for f in range(last+1):
            scene.frame_set(f);deps=bpy.context.evaluated_depsgraph_get()
            ev=obj.evaluated_get(deps);ev.data.vertices.foreach_get('co',fitted[f].ravel())
            vv=fitted[f];lift=float(fixtures[1].evaluated_get(deps).matrix_world.translation.z);lifts.append(lift)
            gap=float(np.min(vv[b,2]-vv[a,2]));gaps.append(gap)
            error=max(float(np.max(abs(vv[lo]-init[lo]))),float(np.max(abs(vv[hi]-init[hi]-[0,0,lift]))))
            contact.append(error)
            if f in [0,event-1,event,last]:
                sizes=np.array([np.ptp(vv[ids,:2],axis=0) for ids in unique_station])
                ratios=np.prod(sizes/initial_size,axis=1)
                # Pre-failure volume is integrated using the station on the outer boundary, correcting fixed seam relief.
                loc=np.array([vv[j[0],2]-init[j[0],2]+stations[i] for i,j in enumerate(unique_station)])
                metric=float(np.trapezoid(ratios*weights,loc)/np.trapezoid(weights,stations))
                if f==event-1:
                    pre=dict(gauge_length_ratio=float(np.diff(loc[gauge])[0]/np.diff(stations[gauge])[0]),minimum_intact_area_ratio=float(ratios.min()),volume_ratio_before_break=metric)
            if gap < -1e-5 or error>2e-5:raise ValueError((cid,f,gap,error))
        assert next(i for i,x in enumerate(gaps) if x>1e-5)==event
        assert max(gaps[:event])<1e-5
        if c['behavior']!='elastic':assert abs(lifts[-1]-lifts[event])<1e-5
        # Evaluate the saved stop pose at the final output frame as well.
        scene.frame_set(FRAMES-1);dg=bpy.context.evaluated_depsgraph_get();final=np.empty_like(fitted[0])
        obj.evaluated_get(dg).data.vertices.foreach_get('co',final.ravel())
        assert np.max(abs(final-fitted[-1]))<1e-6
        metrics=dict(first_crack_frame=event,loss_of_connection_frame=event,first_positive_mesh_gap=gaps[event],final_gap=gaps[-1],maximum_end_to_jaw_displacement_error=max(contact),post_motion_stops_frame=last,**pre)
        np.savez(out/'surface.npz',faces=tri,colors=col,gloss=gloss,lifts=lifts,eye=eye,right=right,up=up,center=center,scale=camera_data.ortho_scale)
        (out/'geometry.json').write_text(json.dumps(metrics,indent=2))
    finally:
        window.scene=prior
        # Delete only the scene and datablocks allocated for this bake.
        objects=list(scene.objects);bpy.data.scenes.remove(scene)
        for ob in objects:
            if ob.users==0:bpy.data.objects.remove(ob)
