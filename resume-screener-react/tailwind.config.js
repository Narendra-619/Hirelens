/** @type {import('tailwindcss').Config} */
export default {
  content: [
    "./index.html",
    "./src/**/*.{js,ts,jsx,tsx}",
  ],
  future: {
    hoverOnlyWhenSupported: true,
  },
  theme: {
    extend: {
      colors: {
        // Warm editorial neutrals. Existing slate-* utilities inherit these.
        slate: {
          50: '#faf8f4',
          100: '#f4f1eb',
          200: '#e5e1da',
          300: '#d1cdc4',
          400: '#8f8a82',
          500: '#78736b',
          600: '#57534e',
          700: '#3f3b37',
          800: '#292624',
          900: '#1a1817',
          950: '#0f0e0d',
        },
        // Single brand accent: terracotta. Existing indigo-* utilities inherit these.
        indigo: {
          50: '#fdf1ec',
          100: '#fbe3d9',
          200: '#f6c7b5',
          300: '#efa48a',
          400: '#e27a58',
          500: '#d05a36',
          600: '#b5452a',
          700: '#93351f',
          800: '#782b1b',
          900: '#64261a',
          950: '#37120b',
        },
      },
      fontFamily: {
        sans: ['"Instrument Sans Variable"', 'system-ui', '-apple-system', 'sans-serif'],
        display: ['"Instrument Serif"', 'Georgia', 'serif'],
      },
      fontSize: {
        '2xs': ['0.625rem', { lineHeight: '0.875rem' }],
        '3xs': ['0.5rem', { lineHeight: '0.75rem' }],
      },
      boxShadow: {
        '2xs': '0 1px rgb(0 0 0 / 0.05)',
        xs: '0 1px 2px 0 rgb(0 0 0 / 0.05)',
        overlay: '0 16px 40px -12px rgb(26 24 23 / 0.18)',
      },
      backdropBlur: {
        xs: '4px',
      },
      zIndex: {
        60: '60',
      },
      animation: {
        fadeIn: 'modal-fade-in 200ms cubic-bezier(0.16, 1, 0.3, 1) forwards',
        slideUp: 'modal-scale-up 240ms cubic-bezier(0.16, 1, 0.3, 1) forwards',
      },
    },
  },
  corePlugins: {
    preflight: false,
  },
  plugins: [],
};
