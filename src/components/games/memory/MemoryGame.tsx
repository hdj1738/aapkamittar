import React, { useState } from 'react';
import { ComponentProps } from '../../../types/index.js';

interface Card {
  id: number;
  image: string;
  matched: boolean;
}

const images = [
  '/assets/img1.png',
  '/assets/img2.png',
  '/assets/img3.png',
  '/assets/img4.png',
  '/assets/img5.png',
  '/assets/img6.png',
];

const shuffleArray = <T,>(array: T[]): T[] => {
  const newArray = [...array];
  for (let i = newArray.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [newArray[i], newArray[j]] = [newArray[j], newArray[i]];
  }
  return newArray;
};

const MemoryGame: React.FC<ComponentProps> = ({ className, id, ariaLabel }) => {
  const [cards, setCards] = useState<Card[]>(() => {
    const doubled = images.concat(images).map((img, idx) => ({ id: idx, image: img, matched: false }));
    return shuffleArray(doubled);
  });
  const [firstIndex, setFirstIndex] = useState<number | null>(null);
  const [secondIndex, setSecondIndex] = useState<number | null>(null);
  const [flipped, setFlipped] = useState<Set<number>>(new Set());

  const handleCardClick = (index: number) => {
    if (flipped.has(index) || firstIndex === index) return;
    const newFlipped = new Set(flipped);
    newFlipped.add(index);
    setFlipped(newFlipped);

    if (firstIndex === null) {
      setFirstIndex(index);
    } else if (secondIndex === null) {
      setSecondIndex(index);
      const firstCard = cards[firstIndex];
      const secondCard = cards[index];
      if (firstCard.image === secondCard.image) {
        setCards(prev => prev.map(c => (c.id === firstCard.id || c.id === secondCard.id ? { ...c, matched: true } : c)));
        setFlipped(new Set());
        setFirstIndex(null);
        setSecondIndex(null);
      } else {
        setTimeout(() => {
          const updated = new Set(flipped);
          updated.delete(firstIndex);
          updated.delete(index);
          setFlipped(updated);
          setFirstIndex(null);
          setSecondIndex(null);
        }, 1000);
      }
    }
  };

  return (
    <div id={id} className={className} aria-label={ariaLabel} style={{ display: 'grid', gridTemplateColumns: 'repeat(4, 1fr)', gap: '10px' }}>
      {cards.map((card, idx) => (
        <div key={card.id} onClick={() => handleCardClick(idx)} style={{ cursor: 'pointer', position: 'relative', width: '100%', paddingBottom: '100%' }}>
          <div style={{ position: 'absolute', inset: 0, backgroundColor: '#ccc', display: 'flex', alignItems: 'center', justifyContent: 'center', fontSize: '24px' }}>
            {(flipped.has(idx) || card.matched) ? <img src={card.image} alt="card" style={{ width: '80%', height: '80%', objectFit: 'cover' }} /> : '❓'}
          </div>
        </div>
      ))}
    </div>
  );
};

export default MemoryGame;
