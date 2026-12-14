import { useEffect } from "react";
import type { FC } from "react";
import confetti from "canvas-confetti";

const Confetti: FC = () => {
  useEffect(() => {
    const colors = ["#6366f1", "#22c55e", "#f59e0b", "#ec4899", "#0ea5e9", "#8b5cf6"];

    // Single gentle burst from center
    confetti({
      particleCount: 60,
      spread: 80,
      origin: { y: 0.65 },
      colors,
      ticks: 150,
      gravity: 1.2,
      scalar: 0.9,
    });

    // Two small side pops, slightly delayed
    setTimeout(() => {
      confetti({
        particleCount: 20,
        angle: 60,
        spread: 40,
        origin: { x: 0.1, y: 0.7 },
        colors,
        ticks: 120,
        gravity: 1.2,
      });
      confetti({
        particleCount: 20,
        angle: 120,
        spread: 40,
        origin: { x: 0.9, y: 0.7 },
        colors,
        ticks: 120,
        gravity: 1.2,
      });
    }, 250);

    return () => {
      confetti.reset();
    };
  }, []);

  return null;
};

export default Confetti;
