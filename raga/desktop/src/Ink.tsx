import { useEffect, useRef } from "react";
const frag = `#version 300 es
precision highp float;
uniform vec2 size;
uniform float time,low,high,hue,energy;
out vec4 color;
mat2 rot(float a){return mat2(cos(a),-sin(a),sin(a),cos(a));}
float hash(vec2 p){return fract(sin(dot(p,vec2(127.1,311.7)))*43758.5453);}
void main(){
 vec2 uv=gl_FragCoord.xy/size;
 vec2 p=(2.*gl_FragCoord.xy-size)/min(size.x,size.y);
 float t=time*.22;
 p*=rot(.36*sin(t*.5)-.46);
 p.x*=.84;
 vec2 q=p;
 float z=0.;
 for(int i=1;i<8;i++){
 float f=float(i);
 q+=.33/f*sin(q.yx*(f*1.65)+t*vec2(1.3,-.94)+f*.44+z*.45);
 z+=cos(q.x*f+q.y*f*.72+t*.5)/f;
 }
 float d=length(q)-.66-.13*low+.11*z;
 float lines=sin(86.*d+z*6.+sin(22.*q.x+t)*2.);
 float silk=pow(.5+.5*lines,5.)*.22+.78;
 float bloom=.34*exp(-2.9*abs(d))+.72*exp(-10.*abs(d+.04))+.19*exp(-18.*abs(d-.20));
 float filaments=pow(.5+.5*cos(147.*d+z*9.),14.)*(.12+.35*high);
 vec3 mint=mix(vec3(.48,1.,.67),vec3(.97,.44,.125),hue);
 vec3 violet=mix(vec3(.48,.22,1.),vec3(.96,.13,.42),hue);
 vec3 ink=mix(violet,mint,smoothstep(-.8,.9,z*.9+q.x*.34));
 ink=mix(ink,vec3(.9,1.,.64),.72*pow(.5+.5*cos(d*8.+z*3.),4.));
 float edge=1.-smoothstep(.48,1.52,length(p));
 float a=(silk+filaments)*bloom*(.84+.36*energy)*edge;
 vec3 c=vec3(.046,.055,.064)+ink*a+vec3(.22,.18,.28)*a*a;
 c+=(hash(gl_FragCoord.xy)-.5)*.046;
 color=vec4(c,1.);
}`;
export function Ink({
  bands,
  playing,
  warm,
  speed,
  level,
  feedback,
  intensity,
  fallback,
}: {
  bands: { current: number[] };
  playing: boolean;
  warm: boolean;
  speed: number;
  level: number;
  feedback: number;
  intensity: number;
  fallback: () => void;
}) {
  const ref = useRef<HTMLCanvasElement>(null);
  const params = useRef({ playing, warm, speed, level, feedback, intensity });
  params.current = { playing, warm, speed, level, feedback, intensity };
  useEffect(() => {
    const canvas = ref.current!,
      gl = canvas.getContext("webgl2", { alpha: false, antialias: false });
    if (!gl) {
      fallback();
      return;
    }
    const program = gl.createProgram()!;
    function shader(type: number, src: string) {
      const s = gl!.createShader(type)!;
      gl!.shaderSource(s, src);
      gl!.compileShader(s);
      if (!gl!.getShaderParameter(s, gl!.COMPILE_STATUS))
        throw Error(gl!.getShaderInfoLog(s) || "Shader error");
      gl!.attachShader(program, s);
      gl!.deleteShader(s);
    }
    try {
      shader(
        gl.VERTEX_SHADER,
        `#version 300 es
 void main(){gl_Position=vec4(vec2(float((gl_VertexID<<1)&2),float(gl_VertexID&2))*2.-1.,0.,1.);}`,
      );
      shader(gl.FRAGMENT_SHADER, frag);
      gl.linkProgram(program);
      if (!gl.getProgramParameter(program, gl.LINK_STATUS))
        throw Error("Shader link failed");
      gl.useProgram(program);
    } catch {
      gl.deleteProgram(program);
      fallback();
      return;
    }
    canvas.addEventListener("webglcontextlost", fallback);

    const loc = (key: string) => gl.getUniformLocation(program, key);
    const [size, t, lo, hi, h, e] = [
      "size",
      "time",
      "low",
      "high",
      "hue",
      "energy",
    ].map(loc);
    const reduce = matchMedia("(prefers-reduced-motion: reduce)");
    let frame = 0,
      last = 0,
      time = 9,
      bass = 0,
      top = 0,
      scale = 1,
      slow = 0;
    function draw(now: number) {
      frame = requestAnimationFrame(draw);
      const dt = now - last;
      if (dt < (scale < 0.7 ? 32 : 15)) return;
      last = now;
      if (dt > 36 && dt < 150) {
        if (++slow > 16) {
          scale = Math.max(0.55, scale * 0.8);
          slow = 0;
        }
      } else slow = 0;
      const w = Math.max(1, Math.round(canvas.clientWidth * scale)),
        height = Math.max(1, Math.round(canvas.clientHeight * scale));
      if (canvas.width !== w || canvas.height !== height) {
        canvas.width = w;
        canvas.height = height;
      }
      const { playing, warm, speed, level, feedback, intensity } =
        params.current;
      const data = bands.current;
      if (reduce.matches) {
        bass = 0;
        top = 0;
      }
      const reactive = playing && !reduce.matches;
      bass +=
        ((reactive ? Math.max(0, ...data.slice(0, 9)) : 0) - bass) *
        (1 - feedback * 0.95);
      top +=
        ((reactive ? Math.max(0, ...data.slice(14)) : 0) - top) *
        (1 - feedback * 0.95);
      if (!reduce.matches)
        time += Math.min(60, dt) * 0.001 * speed * (playing ? 1 + bass : 0.25);
      gl!.viewport(0, 0, w, height);
      gl!.uniform2f(size, w, height);
      gl!.uniform1f(t, time);
      gl!.uniform1f(lo, bass * level);
      gl!.uniform1f(hi, top * level);
      gl!.uniform1f(h, warm ? 1 : 0);
      gl!.uniform1f(
        e,
        ((0.84 + 0.36 * (bass + top) * level) * intensity - 0.84) / 0.36,
      );
      gl!.drawArrays(gl!.TRIANGLES, 0, 3);
    }
    frame = requestAnimationFrame(draw);
    return () => {
      cancelAnimationFrame(frame);
      canvas.removeEventListener("webglcontextlost", fallback);
      gl.deleteProgram(program);
    };
  }, []);
  return <canvas aria-label="Liquid Ink audio visualization" ref={ref} />;
}
