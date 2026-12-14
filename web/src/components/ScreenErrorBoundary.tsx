import React from 'react';

export class ScreenErrorBoundary extends React.Component<{ children: React.ReactNode }, { failed: boolean }> {
  state = { failed: false };

  static getDerivedStateFromError() {
    return { failed: true };
  }

  render() {
    if (!this.state.failed) return this.props.children;
    return (
      <section role="alert" className="max-w-3xl mx-auto p-6 space-y-3">
        <h1 className="text-lg font-semibold">Не удалось открыть интерфейс</h1>
        <p>Обновите страницу. Если ошибка повторится, проверьте, запущен ли GeoEstate.</p>
        <button type="button" className="underline" onClick={() => window.location.reload()}>Обновить страницу</button>
      </section>
    );
  }
}
