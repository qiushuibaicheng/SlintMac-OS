// Authoring tool only. Node 24 + @resvg/resvg-js 2.6.2. No JS in the KMS process.
// JS describes a shot as 1..3 baselines, 17 control points each, and a
// luminous matte. The player uses the song's own palette, timing and ink.
const { resolve } = require('node:path')
const root = resolve(__dirname, '..', '..')
const {Resvg} = require('@resvg/resvg-js')
const {writeFileSync} = require('node:fs')
const {zstdCompressSync} = require('node:zlib')
const W=736,H=830, pi=Math.PI, sin=Math.sin, cos=Math.cos
let seed=1841
const rand=()=> (seed=Math.imul(1664525,seed)+1013904223>>>0)/4294967296
const repeat=(n,f)=>Array.from({length:n},(_,i)=>f(i)).join('')
const path=(d,a=1,c='white')=>`<path fill="${c}" opacity="${a}" d="${d}"/>`
const line=(d,a=.25,w=1)=>`<path fill="none" stroke="white" opacity="${a}" stroke-width="${w}" stroke-linecap="round" d="${d}"/>`
const disk=(x,y,r,a=1,c='white')=>`<circle fill="${c}" cx="${x}" cy="${y}" r="${r}" opacity="${a}"/>`
const ring=(x,y,rx,ry,a,w=1,tilt=0)=>`<ellipse fill="none" stroke="white" stroke-width="${w}" transform="rotate(${tilt} ${x} ${y})" cx="${x}" cy="${y}" rx="${rx}" ry="${ry}" opacity="${a}"/>`
const group=(x,y,angle,k,str)=>`<g transform="translate(${x} ${y}) rotate(${angle}) scale(${k})">${str}</g>`
const halo=(x,y,r,a)=>disk(x,y,r,a,'url(#mist)')
const star=(x,y,k,a)=> group(x,y,0,k,path("M0 -16 Q1 -1 11 0 Q1 1 0 16 Q-1 1 -11 0 Q-1 -1 0 -16Z",a))
const sky=(n)=>repeat(n,()=>disk(rand()*W,rand()*H,.48+rand()*1.18,.08+rand()*.45))
function ridge(base,h,a,phase){
  const d=repeat(101,i=>{
    const t=i/100
    const y=base+h*(.38*sin(12*t+phase)+.25*sin(27*t+4*phase)+.12*sin(55*t+phase)+.14*rand())
    return 'L'+(t*W)+' '+y
  })
  return path('M0 840'+d+'L736 840Z',1,'black')+path('M0 840'+d+'L736 840Z',a)+line('M0 '+base+d,a*1.8,1.2)
}
const bird=(x,y,s)=>group(x,y,-14,s,path('M-19 -6 Q-6 -6 0 0 Q6 -7 18 -5 Q7 -4 0 4 Q-7 -3 -19 -6',.51))
const world=[
  // A tide pool below a fragmented moon.
  ()=>sky(98)+halo(524,187,241,.25)+disk(524,187,61,.54)+disk(504,170,54,1,'black')+
     ring(524,187,84,84,.24)+star(571,112,1,.88)+
     repeat(18,i=>line(`M-18 ${616+i*11} Q220 ${558+i*15} 421 ${627+i*13} T790 ${608+i*12}`,.08+.12*sin(i*.21)**2,1.5))+
     repeat(94,()=>{const d=rand(); return line(`M${517+(rand()-.5)*(86+180*d)} ${626+d*148} h${3+rand()*40}`,.14+rand()*.43,rand()*2.5+.5)}),
  // Planetary transit and a trail of small satellites.
  ()=>sky(165)+halo(205,218,213,.21)+ring(365,427,466,301,.16,1,-47)+ring(365,427,454,290,.1,1,-47)+
      group(182,193,-23,1,ring(0,0,155,32,.45,2)+disk(0,0,81,1,'black')+disk(0,0,81,.67,'url(#dawn)')+
        line('M-155 0A155 32 0 0 0 155 0',.69,4)+ring(0,0,168,37,.36,1))+
      disk(567,679,25,.46,'url(#dawn)')+disk(634,612,7,.62)+star(473,127,1,.9)+star(106,607,.62,.65),
  // Folded paper aircraft and a dotted looping route.
  ()=>sky(54)+halo(527,190,146,.17)+
    '<path d="M-15 639 C420 970 764 613 524 602 S170 778 119 523 S409 213 519 192" stroke="white" fill="none" opacity=".42" stroke-width="2" stroke-dasharray="6 9"/>'+
    group(555,160,-22,1,path("M-92 -40L96 -12L-37 0Z",.72)+path("M-37 0L96 -12L-40 48Z",.33)+path("M-25 16L96 -12L-7 53Z",.9)+path("M-40 48L-25 16L-16 28Z",.54))+
    repeat(4,i=>line(`M${116+i*123} ${181+i*166}l72 -23`,.28,1.2))+star(174,199,.89,.69),
  // Layered peaks, thin atmospheric perspective, migrating birds.
  ()=>sky(78)+halo(351,208,264,.22)+disk(351,208,92,.48,'url(#dawn)')+ring(351,208,104,104,.26)+
    ridge(606,156,.19,1.2)+ridge(680,177,.12,-2.2)+ridge(739,168,.069,3.5)+
    bird(477,170,1.13)+bird(523,141,.68)+bird(541,182,.61)+bird(162,231,.73),
  // An observatory's long exposure.
  ()=>sky(84)+halo(376,408,318,.14)+repeat(25,i=>{
    const r=101+12*i, a=rand()*2*pi, b=a+.33+rand()*1.73
    const x=376+r*cos(a),y=408+r*sin(a)
    return line(`M${x} ${y} A${r} ${r} 0 0 1 ${376+r*cos(b)} ${408+r*sin(b)}`,.07+rand()*.21,1+rand())+disk(x,y,1+rand()*2,.48)
  })+star(435,119,1.08,.85)+star(147,586,.87,.76)+star(518,707,1.35,.76),
  // Harbour, lighthouse and reflected signal.
  ()=>sky(140)+group(573,556,0,1,path("M-12 -87L-506 -294L-598 -172L-12 -80",.18,'url(#beam)')+
    halo(0,-85,81,.51)+disk(0,-85,9,.98)+path("M-13 -72H13L23 49H-23Z M-24 -74V-79H24V-74Z M-18 -96L0 -115L18 -96Z",.55)+
    path("M-17 -35L15 -52L18 -31L-19 -12ZM-19 9L18 -13L21 10L-20 33Z",.72,'black'))+
    path("M0 651L138 609L237 633L397 638L540 583L610 580L736 529V794H0Z",.115)+
    repeat(48,()=>line(`M${rand()*730} ${645+rand()*125} h${rand()*89}`,.14+rand()*.28,1.4))+star(287,189,1.3,.83),
  // Petals on two thin boughs.
  ()=>sky(65)+halo(411,415,369,.12)+
    line("M-14 65 Q147 237 351 177 M744 719 Q522 589 345 706",.33,2)+
    repeat(54,i=>{
      const t=rand(),x=335*t,y=77+297*t-195*t*t+61*(rand()-.5)
      return group(i%2?x:736-x,i%2?y:860-y,rand()*285,rand()*.85+.38,
        path("M0 0 Q-18 -12 -3 -27L0 -22L4 -28Q16 -7 0 0",.14+rand()*.43))
    })+star(482,182,.75,.8),
  // A tape reel, with the tape turning into a wave.
  ()=>sky(68)+halo(160,601,218,.13)+repeat(9,i=>line(`M-16 ${248+i*5}C205 ${768-i*7} 514 ${125-i*7} 789 ${603+i*14}`,.08+i*.019,1.5))+
    repeat(2,i=>group(i?542:167,i?190:634,-30,1,
      ring(0,0,84,84,.25,2)+ring(0,0,70,70,.29,11)+ring(0,0,12,12,.6,3)+
      repeat(5,j=>ring(cos(1.256*j)*40,sin(1.256*j)*40,15,15,.3,2))))+star(192,122,1.05,.86),
  // Sailing boat with two folded sails under contrails.
  ()=>sky(89)+halo(335,600,233,.16)+
     group(350,636,0,1,path("M-101 0H106L70 22H-66Z",.48)+path("M-4 -158 L-4 -10H-92Z",.75,'url(#dawn)')+
     path("M6 -125 Q64 -45 89 -10H6Z",.57)+line("M0 -163V9",.69,3))+
     repeat(14,i=>line(`M0 ${675+i*8} Q161 ${657+i*11} 350 ${676+i*9}T736 ${677+i*9}`,.29-i*.014,1.45))+
     bird(508,196,1.2)+bird(568,150,.72)+bird(217,158,.81)+star(313,193,1.22,.68)
]

// All layers feather to transparent at the pane boundary, no visible rectangle.
function plate(i){
  const svg=`<svg xmlns="http://www.w3.org/2000/svg" width="736" height="830">
    <defs>
     <radialGradient id="mist"><stop stop-color="white"/><stop offset="1" stop-color="white" stop-opacity="0"/></radialGradient>
     <linearGradient id="dawn" x2=".33" y2="1"><stop stop-color="white"/><stop offset="1" stop-color="#222"/></linearGradient>
     <linearGradient id="beam"><stop stop-color="white" stop-opacity="0"/><stop offset="1" stop-color="white"/></linearGradient>
    </defs><rect width="736" height="830" fill="black"/>${world[i]()}</svg>`
  const data=new Resvg(svg).render().pixels, plane=Buffer.alloc(W*H)
  for(let y=0;y<H;y++)for(let x=0;x<W;x++){
    const p=y*W+x
    const feather=Math.min(1,x/96,(735-x)/96,y/115,(829-y)/115)
    plane[p]=Math.round(data[4*p]*feather*feather*(3-2*feather))
  }
  return zstdCompressSync(plane)
}
// rows, centre, path excursion, slope, harmonic, scaling peak,
// alignment, timing. Positive and negative alignment are reflected for
// the next row. Keep line breaks in the runtime where glyph widths are known.
const shots=[
 [1,432,-53,24,1, 36,  0,0], [2,443, 20,-32,1,-32, 63,2], [1,422, -28,-82,2, 42,-25,1],
 [2,439, -8,  0,1, 30,-90,3], [1,434, 55,  0,1,-33,  0,4], [2,371,  0,-24,1, 42,-42,5],
 [1,439,-25,-32,2,-48, 20,2], [2,450, 31,  9,2, 32,  0,0], [1,349, 14,-62,1,  0,  0,1],
 [2,398, 14, 24,1,-40, 70,1], [1,446, 40,-58,2,-32,  0,0], [2,437,-26,-18,1, 27,-72,3],
 [1,422, 12,  0,2, 51,  0,5], [3,447, 16, 22,2,-36, 53,0], [1,348,-51,-48,1, 29,-62,2],
 [2,448, 17,-11,2,-29, 42,4], [1,444,-38, 57,1, 36, 14,1], [2,380,-15,-13,1, 32, 54,3],
 [1,431, 37, 35,2,-40, 13,4], [3,438, -9,-13,1, 30, 60,1], [1,450, 53,-35,1,-32,-40,5],
 [2,444,-22, 24,2, 40, 48,4], [1,441,-51,  0,1,  0,  0,3], [2,385,  8,  9,1,-39,-83,2],
 [1,434, 47,-22,2, 38, -8,0], [2,442,-26,  0,1,-40, 41,3], [1,346, 17, 60,2,-36,-14,4],
 [3,439,  0, 18,1, 42,-73,3], [1,453,-56, 38,1, 30, 16,4], [2,452, 31, -9,2,-35, 60,2],
 [1,428,-37,-52,2, 28,  0,1], [2,441,-19,-32,1, 33, 72,5], [1,346, 31, 22,2, 46,-57,0],
 [3,450,-12, 18,2, 40, 44,2], [1,436, 56, 58,1,-36,  0,5], [2,358, 13, 22,2,  0,-62,1]
]
function plan([lines,cy,arch,tilt,harmonic,scale,align,arrival],id){
  let shape=[]
  for(let n=0;n<=16;n++){
    const t=n/16, z=2*t-1
    const y=arch*(sin(t*pi*harmonic)-(harmonic===1?.5:0))+tilt*z
    const profiles=[cos(pi*z),z,-z,-cos(pi*z),sin(2*pi*t),cos(pi*z/2)*2-1]
    const size=100+scale*profiles[(id+Math.floor(id/9))%profiles.length]
    shape.push('{'+[Math.round(y),Math.round(size)].join(',')+'}')
  }
  return '{'+[lines,cy,align,arrival].join(',')+',{'+shape.join(',')+'}}'
}
const plates=world.map((_,i)=>plate(i))
const bytes=Buffer.concat(plates)
const offsets=[0]
for(const p of plates)offsets.push(offsets.at(-1)+p.length)
if(shots.length!==36 || world.length!==9 || bytes.length>2000000)throw Error('MV asset limits')
writeFileSync(resolve(root, 'ui', 'assets', 'lyric-scenes.zst'), bytes)
writeFileSync(resolve(root, 'native', 'lyric_paths.h'), `/* Generated by build_lyric_scenes.cjs. Do not edit. */
static const unsigned mv_offsets[10]={${offsets.join(',')}};
static const struct MVShot {
    int rows,cy,align,entrance;
    struct {short y,z;} points[17];
} mv_shots[36]={
    ${shots.map(plan).join(',\n    ')}
};
`)
console.log(shots.length+' layouts / '+plates.length+' worlds, '+bytes.length+' bytes')
