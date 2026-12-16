import * as esbuild from 'esbuild';

await esbuild.build({
  entryPoints: ['src/mount.jsx'],
  bundle: true,
  format: 'iife',
  platform: 'browser',
  target: ['es2020'],
  jsx: 'automatic',
  minify: true,
  legalComments: 'none',
  define: {
    'process.env.NODE_ENV': '"production"'
  },
  outfile: 'dist/pillnav.bundle.js'
});
