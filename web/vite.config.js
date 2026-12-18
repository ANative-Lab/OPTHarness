import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';
import {readFileSync,readdirSync} from 'node:fs';
import {fileURLToPath} from 'node:url';

// The production UI uses classic scripts because existing form handlers are global.
// Preserve those scripts in optional Vite builds without migrating the application.
const assets=fileURLToPath(new URL('./assets/',import.meta.url));
export default defineConfig({
  plugins:[react(),{
    name:'optharness-workspace-scripts',
    generateBundle(){
      for(const name of readdirSync(assets).filter(name=>name.endsWith('.js')))
        this.emitFile({type:'asset',fileName:'assets/'+name,source:readFileSync(assets+name,'utf8')});
      for(const name of readdirSync(assets+'model-icons').filter(name=>name.endsWith('.svg')||name==='LICENSE'))
        this.emitFile({type:'asset',fileName:'assets/model-icons/'+name,source:readFileSync(assets+'model-icons/'+name,'utf8')});
    },
  }],
  server:{proxy:{'/api':process.env.OPTHARNESS_DEV_API_URL||'http://127.0.0.1:8773'}},
});
