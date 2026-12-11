/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  corePlugins: {
    preflight: false,
  },
  theme: {
    extend: {
      colors: {
        sidebar: "#0B1220",
        canvas: "#F4F6F9",
      },
    },
  },
  plugins: [],
};
