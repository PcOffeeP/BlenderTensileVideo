"""Discrete, authored case matrix. Dimensions use the original scene's unit system."""
from model import HARDWARE

JAWS = dict(HARDWARE, mandrel='内衬芯棒筒夹', wide='宽幅软面压板', socket='灌封端套', seat='分瓣承肩座')
NAMES = {'neck':'颈缩后全断','snap':'小变形全断','elastic':'伸长后全断回缩','root':'夹口根部断开','slip':'上端完整滑脱','partial':'双侧开裂仍连接','tow':'纤维束逐束断开','neck_hold':'颈缩后停止加载','load_hold':'伸长后停止加载'}
def case(cid,family,material,profile,section,jaw,surface,color,width,end,depth,mode,axis,frame,t,z=0,**extras):
    return dict(id='v2_'+cid,family=family,material=material,profile=profile,section=section,jaw=jaw,surface=surface,color=color,width=width,end=end,depth=depth,behavior=mode,axis=axis,frame=frame,t=t,z=z,shoulder=.68,**extras)
M,P,C,K='金属','高分子','复材','陶瓷'
V,H='vertical','horizontal'
new=[
case('steel_tube',M,'退火态不锈钢','等径薄壁管','tube','mandrel','brush','C8CED0',.87,.87,.87,'neck',V,'slate',7,wall=.075),
case('bronze_ligament',M,'磷青铜带','双侧弧形减薄腰板','flat','wedge','brass','BE905B',1.35,1.35,.15,'neck',H,'green',8,-.25,edge_cut=.39),
case('nickel_wire',M,'退火态镍','细径圆丝与灌封端套','round','socket','brush','B5BAB9',.30,.30,.30,'neck',V,'cream',9,.16),
case('film_root',P,'着色聚乙烯薄膜','宽幅等宽薄膜','flat','wide','satin','D9A757',1.63,1.63,.049,'root',V,'slate',7,-1.68,amplitude=.255),
case('tpe_rib',P,'热塑性弹性体','纵向三筋挤出带','rib','plate','satin','429D96',1.09,1.09,.20,'elastic',H,'cream',9,.17,amplitude=.38),
case('pa_waist',P,'增韧聚酰胺','窄腰宽肩厚哑铃片','flat','air','matte','AB7695',.52,1.49,.32,'elastic',V,'green',8,.08,amplitude=.20),
case('carbon_tow',C,'碳纤维干束','平行子束与灌封端套','tow','socket','fiber','5D6772',.76,.76,.20,'tow',H,'cream',8,-.08),
case('basalt_weave',C,'玄武岩纤维／环氧','编织宽板与深色端贴片','flat','wide','weave','93816C',1.42,1.42,.19,'snap',V,'green',9,-.17,tabs=True),
case('flax_strip',C,'亚麻纤维／树脂','带端贴片的厚层板','flat','wedge','weave','CCA77C',.86,.86,.32,'snap',H,'slate',7,.22,tabs=True),
case('zirconia_button',K,'氧化锆','大端头承肩圆棒','button','seat','porcelain','E5D8BD',.52,.88,.52,'snap',H,'slate',8,-.16),
case('alumina_bridge',K,'着色氧化铝','宽片双侧起裂','flat','plate','ceramic','9BB5AE',1.34,1.46,.17,'partial',V,'cream',7,.08),
case('sic_bar',K,'碳化硅','厚矩形长条','square','wedge','ceramic','595D65',.80,.80,.56,'snap',H,'green',9,-.20)]
pairs=[
case('cu_tube',M,'退火态铜','薄壁圆管','tube','mandrel','copper','C47F59',.72,.72,.72,'neck',H,'slate',8,.1,wall=.085),
case('cu_sheet',M,'退火态铜','宽肩薄片','flat','plate','copper','C47F59',.67,1.46,.115,'neck',H,'slate',8,.1),
case('tpu_cord',P,'着色热塑性聚氨酯','等径圆绳','round','collet','satin','5F9FAA',.53,.53,.53,'elastic',V,'cream',8,-.14,amplitude=.38),
case('tpu_belt',P,'着色热塑性聚氨酯','宽幅扁带','flat','wide','satin','5F9FAA',1.34,1.34,.16,'elastic',V,'cream',8,-.14,amplitude=.38),
case('ge_rod',C,'玻纤／环氧','单向拉挤圆杆','round','collet','fiber','ABAC70',.64,.64,.64,'snap',V,'slate',8,.12),
case('ge_panel',C,'玻纤／环氧','平纹织物增强宽板','flat','wide','weave','ABAC70',1.38,1.38,.20,'snap',V,'slate',8,.12,tabs=True),
case('ao_button',K,'致密氧化铝','带头承肩圆棒','button','seat','porcelain','E2D8CA',.51,.91,.51,'snap',H,'green',8,-.12),
case('ao_paddle',K,'致密氧化铝','宽肩窄腰扁片','flat','plate','porcelain','E2D8CA',.64,1.37,.23,'snap',H,'green',8,-.12)]
for c in new:c['group']='新试样与装夹'
for i,c in enumerate(pairs):
    c['group']='同材料换形态';c['paired_with']=pairs[i^1]['id']
variants=[]
for i,cid,mode in [(3,'film_slip','slip'),(10,'alumina_through','snap'),(0,'steel_hold','neck_hold'),(4,'tpe_hold','load_hold')]:
    c=dict(new[i],id='v2_'+cid,behavior=mode,group='同外观换结果',paired_with=new[i]['id'])
    new[i]['paired_with']=c['id'];variants.append(c)
CASES={c['id']:c for c in new+pairs+variants}
