import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { resolve } from 'node:path';

const root = resolve(import.meta.dirname, '..');
const windows = process.platform === 'win32';
const python = resolve(root, '.venv', windows ? 'Scripts/python.exe' : 'bin/python');
const setupML = process.argv.includes('--setup-ml');
const setupLLM = process.argv.includes('--setup-llm');

function supportsPython([command, ...args], ml) {
  const check = ml ? '(3, 11) <= sys.version_info < (3, 15)' : 'sys.version_info >= (3, 11)';
  return spawnSync(command, [...args, '-c', `import sys; sys.exit(not (${check}))`],
    { cwd: root, stdio: 'ignore' }).status === 0;
}

function run(command, ...args) {
  const result = spawnSync(command, args, { cwd: root, stdio: 'inherit' });
  if (result.error) throw result.error;
  if (result.status !== 0) process.exit(result.status ?? 1);
}

if (Number(process.versions.node.split('.')[0]) < 24) {
  console.error('Для запуска Сигнала нужен Node.js 24 или новее.');
  process.exit(1);
}

if (!existsSync(python)) {
  // Prefer a Python with ONNX Runtime wheels even when the first command is npm start.
  const candidates = windows ? [['python'], ['py', '-3'], ['python3']] : [['python3'], ['python']];
  const versions = ['3.14', '3.13', '3.12', '3.11'].map(v => windows ? ['py', '-' + v] : ['python' + v]);
  const launcher = [...candidates, ...versions].find(cmd => supportsPython(cmd, true))
    ?? (!setupML && candidates.find(cmd => supportsPython(cmd, false)));
  if (!launcher) {
    console.error(setupML ? 'Для локального анализа нужен Python 3.11–3.14.' :
      'Установите Python 3.11 или новее и повторите npm start.');
    process.exit(1);
  }
  console.log('Создаём окружение .venv…');
  run(...launcher, '-m', 'venv', '.venv');
}

if (setupML && !supportsPython([python], true)) {
  console.error('Нужен Python 3.11–3.14. Сохраните текущую .venv под другим именем и повторите npm run setup:ml.');
  process.exit(1);
}

console.log('Проверяем зависимости сервера…');
const pip = ['-m', 'pip', 'install', '--disable-pip-version-check', '--quiet'];
run(python, ...pip, '-r', 'requirements.txt');
if (setupLLM) {
  run(python, '-m', 'backend.llm_files');
} else if (setupML) {
  console.log('Устанавливаем библиотеки для локального анализа…');
  run(python, ...pip, '--only-binary=:all:', '-r', 'requirements-ml.txt');
  run(python, '-m', 'backend.model_files');
} else {
  await import('./build.mjs');
  run(python, '-m', 'backend');
}
