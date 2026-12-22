import { Suspense, useMemo, useRef } from 'react';
import { Canvas, useFrame } from '@react-three/fiber';
import { MeshDistortMaterial } from '@react-three/drei';
import * as THREE from 'three';

// Decorative heart that beats at the measured rate. aria-hidden: the heart rate is also shown as text.

function Heart3D({ bpm, review }: { bpm: number; review: boolean }) {
  const meshRef = useRef<THREE.Mesh>(null);
  const pulse = useRef(1);

  useFrame((state) => {
    const mesh = meshRef.current;
    if (!mesh) return;
    const time = state.clock.getElapsedTime();
    const beat = 60 / Math.max(bpm, 30);
    const t = (time % beat) / beat;
    let target = 1.0;
    if (t < 0.15) target = 1.0 + Math.sin((t / 0.15) * Math.PI) * 0.25;
    else if (t > 0.25 && t < 0.4) target = 1.0 + Math.sin(((t - 0.25) / 0.15) * Math.PI) * 0.15;
    pulse.current = THREE.MathUtils.lerp(pulse.current, target, 0.2);
    mesh.scale.setScalar(pulse.current);
    mesh.rotation.y += 0.01;
    mesh.rotation.z = Math.sin(time * 0.5) * 0.1;
  });

  const shape = useMemo(() => {
    const s = new THREE.Shape();
    s.moveTo(0, 0);
    s.bezierCurveTo(0, -0.75, -0.75, -0.75, -0.75, 0);
    s.bezierCurveTo(-0.75, 0.75, 0, 1.1, 0, 1.5);
    s.bezierCurveTo(0, 1.1, 0.75, 0.75, 0.75, 0);
    s.bezierCurveTo(0.75, -0.75, 0, -0.75, 0, 0);
    return s;
  }, []);
  const colour = review ? '#a78bfa' : '#00f5d4';

  return (
    <group rotation={[Math.PI, 0, 0]} scale={0.8}>
      <mesh ref={meshRef}>
        <extrudeGeometry args={[shape, { depth: 0.4, bevelEnabled: true, bevelSegments: 2, steps: 2, bevelSize: 0.1, bevelThickness: 0.1 }]} />
        <MeshDistortMaterial color={colour} speed={2} distort={0.2} radius={1} emissive={colour} emissiveIntensity={0.6} roughness={0.2} metalness={0.8} />
      </mesh>
    </group>
  );
}

export default function HeartPulse({ bpm, review }: { bpm: number; review: boolean }) {
  return (
    <div className="heart-3d-wrap" aria-hidden="true">
      <Canvas camera={{ position: [0, 0, 4], fov: 40 }}>
        <Suspense fallback={null}>
          <ambientLight intensity={0.5} />
          <pointLight position={[10, 10, 10]} intensity={1} />
          <Heart3D bpm={bpm} review={review} />
        </Suspense>
      </Canvas>
    </div>
  );
}
