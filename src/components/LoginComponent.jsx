import React, { useState, useEffect, useCallback } from 'react';
import PropTypes from 'prop-types';

/**
 * LoginComponent
 *
 * A lightweight, memoized login form that measures the time taken to submit
 * credentials and displays the duration in seconds with tenths precision.
 *
 * Props:
 * - onLogin: function(credentials) => Promise
 *   Called when the form is submitted. Should return a promise that resolves
 *   on successful login or rejects with an error message.
 * - className?: string
 *   Optional CSS class for the root element.
 */
const LoginComponent = React.memo(function LoginComponent({ onLogin, className }) {
  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);
  const [duration, setDuration] = useState(null);

  const handleSubmit = useCallback(async (e) => {
    e.preventDefault();
    setError('');
    setLoading(true);
    const start = performance.now();
    try {
      await onLogin({ username, password });
      const end = performance.now();
      setDuration(((end - start) / 1000).toFixed(1));
    } catch (err) {
      setError(err.message || 'Login failed');
    } finally {
      setLoading(false);
    }
  }, [username, password, onLogin]);

  useEffect(() => {
    // Reset duration when credentials change
    setDuration(null);
  }, [username, password]);

  return (
    <form className={className} onSubmit={handleSubmit} aria-label="login form">
      <div>
        <label htmlFor="username">Username</label>
        <input
          id="username"
          type="text"
          value={username}
          onChange={(e) => setUsername(e.target.value)}
          required
          disabled={loading}
        />
      </div>
      <div>
        <label htmlFor="password">Password</label>
        <input
          id="password"
          type="password"
          value={password}
          onChange={(e) => setPassword(e.target.value)}
          required
          disabled={loading}
        />
      </div>
      {error && <p role="alert" style={{ color: 'red' }}>{error}</p>}
      <button type="submit" disabled={loading}>
        {loading ? 'Logging in...' : 'Login'}
      </button>
      {duration !== null && (
        <p aria-live="polite">Login took {duration}s</p>
      )}
    </form>
  );
});

LoginComponent.propTypes = {
  onLogin: PropTypes.func.isRequired,
  className: PropTypes.string,
};

export default LoginComponent;
