import React, { useState, useEffect } from 'react';

/**
 * FeatureComponent
 *
 * A simple timer that counts elapsed seconds from mount.
 * It updates every second and displays the count.
 */
const FeatureComponent = () => {
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    const interval = setInterval(() => {
      setSeconds((prev) => prev + 1);
    }, 1000);
    return () => clearInterval(interval);
  }, []);

  return (
    <div className="timer-container" style={{ fontSize: '1.5rem', fontWeight: 'bold' }}>
      Seconds elapsed: {seconds}
    </div>
  );
};

export default FeatureComponent;
