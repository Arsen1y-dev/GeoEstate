/** @type {import('tailwindcss').Config} */
const system = ['-apple-system', 'BlinkMacSystemFont', 'system-ui', 'sans-serif'];

export default {
  darkMode: 'class',
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      fontFamily: { sans: system, mono: system },
      borderRadius: { lg: '0.75rem', xl: '1rem', '2xl': '1.5rem' },
      boxShadow: { sm: '0 2px 6px #10142b05, 0 5px 24px #10142b05' },
      colors: {
        slate: {
          50: '#f5f5f7', 100: '#f1f1f4', 200: '#e5e5ea', 300: '#d1d1d6',
          400: '#aaaab2', 500: '#696970', 600: '#57575f', 700: '#39393e',
          800: '#2c2c2e', 900: '#1c1c1e', 950: '#101012',
        },
        brand: {
          50: '#edf6ff', 100: '#daedff', 200: '#b8deff', 300: '#85c5ff',
          400: '#50aaff', 500: '#007aff', 600: '#0071eb', 700: '#0066d6',
          800: '#005bbd', 900: '#004899', 950: '#092751',
        },
      },
    },
  },
};
