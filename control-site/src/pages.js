import home from '../public/index.html';
import homeScript from '../public/home.js.txt';
import titleGraphics from '../public/title-graphics/index.html';
import titleGraphicsScript from '../public/title-graphics/page.js.txt';

const HTML = 'text/html; charset=utf-8';
const SCRIPT = 'text/javascript; charset=utf-8';

// Every page and script the site serves. Anything not listed here is not found. The scripts end
// in .txt so that Wrangler packs them as text instead of running them in the Worker.
export const pages = {
    '/': [HTML, home],
    '/home.js': [SCRIPT, homeScript],
    '/title-graphics/': [HTML, titleGraphics],
    '/title-graphics/page.js': [SCRIPT, titleGraphicsScript],
};
