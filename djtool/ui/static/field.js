// The light behind the glass: slow liquid colour with thin caustic lines, tinted by the track's key.
// Drawn small and scaled up, at 30 frames a second, and only while the window is visible.

const VERT = 'attribute vec2 p;void main(){gl_Position=vec4(p,0.,1.);}';
const FRAG = `precision highp float;
uniform vec2 size; uniform float time, pulse; uniform vec3 deep, body, glow;
float hash(vec2 p){ p=fract(p*vec2(123.34,456.21)); p+=dot(p,p+45.32); return fract(p.x*p.y); }
float noise(vec2 p){ vec2 i=floor(p), f=fract(p); f=f*f*f*(f*(f*6.-15.)+10.);
  return mix(mix(hash(i),hash(i+vec2(1,0)),f.x),mix(hash(i+vec2(0,1)),hash(i+vec2(1,1)),f.x),f.y); }
float fbm(vec2 p){ float a=.5,s=0.; for(int i=0;i<4;i++){ s+=a*noise(p); p=mat2(1.6,1.2,-1.2,1.6)*p; a*=.5; } return s; }
void main(){
  vec2 uv=gl_FragCoord.xy/size, p=uv; p.x*=size.x/size.y;
  float t=time*.035;
  vec2 q=vec2(fbm(p*1.3+vec2(t,-t*.6)), fbm(p*1.3+vec2(4.2-t*.7,1.7+t)));
  vec2 r=vec2(fbm(p*1.1+2.2*q+vec2(1.7,9.2)+t*.8), fbm(p*1.1+2.2*q+vec2(8.3,2.8)-t*.6));
  float f=fbm(p*1.2+2.4*r);
  vec3 c=mix(deep, body, smoothstep(.22,.78,f));
  c=mix(c, glow, smoothstep(.52,.92,r.x)*.62);
  // caustics: bright where the warped surface folds
  float fold=abs(sin((f*2.6+r.y*2.2+q.x)*6.2831));
  float line=pow(1.-fold,9.);
  c+=glow*line*(.20+.34*pulse)*smoothstep(.28,.7,f);
  c*=1.+pulse*.16;
  c*=mix(.62,1.08,smoothstep(1.25,.15,length(uv-vec2(.5,.6))));   // quieter corners
  c=pow(clamp(c,0.,1.),vec3(.4545));
  c+=(hash(gl_FragCoord.xy+fract(time))-.5)/128.;                 // no banding
  gl_FragColor=vec4(c,1.);
}`;

// OKLCH to linear RGB, so colours match the ones in the stylesheet
export function oklch(L, C, h) {
  const a = C * Math.cos(h * Math.PI / 180), b = C * Math.sin(h * Math.PI / 180);
  const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
  const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
  const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
  return [4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s,
    -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s,
    -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s].map(v => Math.min(1, Math.max(0, v)));
}

export function startField(canvas, read) {
  const gl = canvas.getContext('webgl', { antialias: false, alpha: false, powerPreference: 'low-power',
    preserveDrawingBuffer: true });
  if (!gl) return;                                                // the stylesheet's gradient stays
  const still = matchMedia('(prefers-reduced-motion: reduce)');
  let u, lost = false;
  const setup = () => {
    const prog = gl.createProgram();
    for (const [type, src] of [[gl.VERTEX_SHADER, VERT], [gl.FRAGMENT_SHADER, FRAG]]) {
      const s = gl.createShader(type);
      gl.shaderSource(s, src); gl.compileShader(s); gl.attachShader(prog, s);
    }
    gl.linkProgram(prog); gl.useProgram(prog);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
    gl.enableVertexAttribArray(0); gl.bindAttribLocation(prog, 0, 'p');
    const loc = gl.getAttribLocation(prog, 'p');
    gl.enableVertexAttribArray(loc); gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);
    u = Object.fromEntries(['size', 'time', 'pulse', 'deep', 'body', 'glow'].map(n => [n, gl.getUniformLocation(prog, n)]));
  };
  const resize = () => {
    const k = Math.min(0.5, 720 / innerWidth);
    canvas.width = Math.round(innerWidth * k); canvas.height = Math.round(innerHeight * k);
    gl.viewport(0, 0, canvas.width, canvas.height);
  };
  canvas.addEventListener('webglcontextlost', e => { e.preventDefault(); lost = true; });
  canvas.addEventListener('webglcontextrestored', () => { lost = false; setup(); resize(); });
  addEventListener('resize', resize);
  setup(); resize();
  let before = 0, lastHue = null;
  const frame = now => {
    requestAnimationFrame(frame);
    const { hue, pulse } = read();
    if (lost || now - before < 32 || (still.matches && hue === lastHue && before)) return;
    before = now; lastHue = hue;
    gl.uniform2f(u.size, canvas.width, canvas.height);
    gl.uniform1f(u.time, still.matches ? 40 : 40 + now / 1000);
    gl.uniform1f(u.pulse, pulse);
    // the second colour leans towards blue, so greens and yellows don't turn to mud
    const lean = Math.sin((235 - hue) * Math.PI / 180) >= 0 ? 1 : -1;
    gl.uniform3fv(u.deep, oklch(0.2, 0.07, hue + lean * 24));
    gl.uniform3fv(u.body, oklch(0.42, 0.13, hue));
    gl.uniform3fv(u.glow, oklch(0.74, 0.13, hue + lean * 34));
    gl.drawArrays(gl.TRIANGLES, 0, 3);
  };
  requestAnimationFrame(frame);
}
