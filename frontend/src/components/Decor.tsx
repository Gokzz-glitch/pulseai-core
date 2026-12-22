import { useEffect, useRef } from 'react';
import { Canvas } from '@react-three/fiber';
import { Float, MeshDistortMaterial, Sphere, PerspectiveCamera } from '@react-three/drei';

// Decorative only, aria-hidden, loaded lazily and never rendered when motion is off (reduced-motion
// preference or the user's pause button). Nothing here carries information.

function Particles() {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = canvasRef.current;
    const ctx = canvas?.getContext('2d');
    if (!canvas || !ctx) return;
    let W = window.innerWidth, H = window.innerHeight;
    canvas.width = W; canvas.height = H;
    const ps = Array.from({ length: 60 }, () => ({
      x: Math.random() * W, y: Math.random() * H,
      vx: (Math.random() - 0.5) * 0.3, vy: (Math.random() - 0.5) * 0.3,
      r: Math.random() * 1.5 + 0.5, a: Math.random(),
      color: Math.random() > 0.5 ? '0,245,212' : '167,139,250',
    }));
    let raf = 0;
    const draw = () => {
      ctx.clearRect(0, 0, W, H);
      for (const p of ps) {
        p.x += p.vx; p.y += p.vy;
        if (p.x < 0) p.x = W;
        if (p.x > W) p.x = 0;
        if (p.y < 0) p.y = H;
        if (p.y > H) p.y = 0;
        ctx.beginPath(); ctx.arc(p.x, p.y, p.r, 0, Math.PI * 2);
        ctx.fillStyle = `rgba(${p.color},${p.a * 0.6})`; ctx.fill();
      }
      raf = requestAnimationFrame(draw);
    };
    draw();
    const resize = () => { W = window.innerWidth; H = window.innerHeight; canvas.width = W; canvas.height = H; };
    window.addEventListener('resize', resize);
    return () => { cancelAnimationFrame(raf); window.removeEventListener('resize', resize); };
  }, []);
  return <canvas ref={canvasRef} id="particle-canvas" aria-hidden="true" />;
}

export default function Decor() {
  return (
    <div aria-hidden="true">
      <div className="bg-canvas-wrap">
        <Canvas>
          <PerspectiveCamera makeDefault position={[0, 0, 10]} />
          <ambientLight intensity={0.4} />
          <pointLight position={[10, 10, 10]} intensity={1.5} color="#00f5d4" />
          <pointLight position={[-10, -10, -10]} intensity={1.5} color="#a78bfa" />
          <Float speed={2} rotationIntensity={0.5} floatIntensity={0.5}>
            <Sphere args={[1.5, 64, 64]} position={[8, 4, -10]}><MeshDistortMaterial color="#00f5d4" speed={2} distort={0.4} /></Sphere>
          </Float>
          <Float speed={3} rotationIntensity={1} floatIntensity={1}>
            <Sphere args={[1, 64, 64]} position={[-8, -6, -8]}><MeshDistortMaterial color="#a78bfa" speed={3} distort={0.5} /></Sphere>
          </Float>
        </Canvas>
      </div>
      <Particles />
    </div>
  );
}
