// A deterministic field of projected points for the shared resource.
const tau=2*Math.PI
function globe(canvas){
  const ctx=canvas.getContext('2d')
  const R=canvas.width/2
  ctx.translate(R,R)
  let seed=377
  const rand=()=> (seed=seed*16807%2147483647)/2147483647
  ctx.globalCompositeOperation='lighter'
  for(let k=0;k<5500;k++){
    const x=(rand()*2-1)*R,y=(rand()*2-1)*R
    ctx.fillStyle='rgba(154,229,255,'+rand()**5*.6+')'
    const r=rand()**4*2+0.5
    ctx.fillRect(x,y,r,r)
  }
  for(let i=0;i<=230;i++){
    const lat=(i/230-.5)*Math.PI, l=Math.cos(lat)
    const count=Math.floor(l*455)
    for(let j=0;j<count;j++){
      const a=tau*j/count+lat*.24
      const ripple=Math.sin(a*3+lat*5)*.07+Math.cos(7*a-lat*2)*.03
      const d=.65+l*ripple+rand()**12*.055
      const x=d*l*Math.cos(a),y=d*Math.sin(lat),z=d*l*Math.sin(a)
      const u=x*.933+y*.36,v=(y*.933-x*.36)*.91+z*.414
      const glow=.18+.8*(.5+.5*Math.sin(11*lat+3*Math.sin(3*a+lat)))**4
      const power=(z>0?.15:1)*(.18+.82*glow)*(.5+rand()*.8)
      const radius=(z>0?.88:1.65)*(.35+glow)
      ctx.fillStyle='rgba('+(u>0?56:86)+','+(u>0?165:243)+',245,'+power+')'
      ctx.fillRect(u*R,v*R,radius,radius)
    }
  }
}

// Project a swept tube with a reflective material. Different knots distinguish workers.
function sculpture(canvas,index) {
  const ctx=canvas.getContext('2d'), w=canvas.width
  const image=ctx.createImageData(w,w),depth=new Float32Array(w*w).fill(-Infinity)
  const point=t=>index?
    [Math.cos(3*t)*(.71+.31*Math.cos(2*t)),Math.sin(3*t)*(.71+.31*Math.cos(2*t)),.38*Math.sin(2*t)]:
    [Math.sin(t)*.32+.67*Math.sin(2*t),Math.cos(t)*.32-.67*Math.cos(2*t),.34*Math.sin(3*t)]
  const cross=([a,b,c],[d,e,f])=>[b*f-c*e,c*d-a*f,a*e-b*d]
  const unit=v=>v.map(x=>x/Math.hypot(...v))
  const bands=[.06,.09,.85,.99,.51,.38,.06,.13,.92,.97,.55,.76,.16,.2,.86,.97,.7]
  for(let i=0;i<2400;i++){
    const t=i*tau/2400,p=point(t), tangent=unit(point(t+.001).map((x,k)=>x-p[k]))
    const u=unit(cross(tangent,[0,0,1])),v=cross(tangent,u)
    for(let j=0;j<360;j++){
      const a=j*tau/360, cos=Math.cos(a),sin=Math.sin(a)
      const nx=u[0]*cos+v[0]*sin,ny=u[1]*cos+v[1]*sin,nz=v[2]*sin
      if(nz<0)continue
      const r=index?.194:.25
      const x=Math.floor(w*(.5+.389*(p[0]+r*nx))),y=Math.floor(w*(.5+.389*(p[1]+r*ny)))
      const z=p[2]+r*nz
      const t2=8+7.98*Math.sin(2*nz*(ny*.76+nx*.37)+.32*p[0]-.48*p[1]+.6*nz)
      const n=Math.floor(t2),f=t2-n
      const light=(bands[n]+(bands[n+1]-bands[n])*f)*(.85+.22*z)+.13*(1-nz)
      const shine=Math.max(0,light-.56)*1.65
      for(let yy=y;yy<=y+2;yy++)for(let xx=x;xx<=x+2;xx++){
        const pos=yy*w+xx
        if(z<depth[pos])continue
        depth[pos]=z
        const b=4*pos
        image.data[b]=index?light*270:light*76+shine*218
        image.data[b+1]=index?light*114+shine*159:light*124+shine*170
        image.data[b+2]=index?light*38+shine*260:light*268+shine*68
        image.data[b+3]=255
      }
    }
  }
  ctx.putImageData(image,0,0)
}
const artCache=new Map()
function drawArt(){
  document.querySelectorAll('canvas').forEach(c=>{
    const id=c.dataset.art
    if(!artCache.has(id)){
      const source=document.createElement('canvas')
      source.width=source.height=c.width
      if(id==='globe') globe(source)
      else sculpture(source,id==='B')
      artCache.set(id,source)
    }
    c.getContext('2d').drawImage(artCache.get(id),0,0)
  })
}
