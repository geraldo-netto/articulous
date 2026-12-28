import type { CodeBlocksAPI } from '../../articulous/theme_assets/contracts/code-blocks';

declare const blocks: CodeBlocksAPI;
for (const root of [document, document.createElement('section'), document.createDocumentFragment()]) {
  for (const controller of blocks.init(root, 'pre')) controller.dispose();
}
// @ts-expect-error Text nodes cannot query for descendants.
blocks.init(document.createTextNode('code'));
