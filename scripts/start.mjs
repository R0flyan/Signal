import { spawnSync } from 'node:child_process';
import { existsSync } from 'node:fs';
import { resolve } from 'node:path';

const root = resolve(import.meta.dirname, '..');
const windows = process.platform === 'win32';
const python = resolve(root, '.venv', windows ? 'Scripts/python.exe' : 'bin/python');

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
  const candidates = windows ? [['py', '-3'], ['python'], ['python3']] : [['python3'], ['python']];
  const launcher = candidates.find(([command, ...args]) =>
    spawnSync(command, [...args, '-c', 'import sys; sys.exit(sys.version_info < (3, 11))'],
      { cwd: root, stdio: 'ignore' }).status === 0);
  if (!launcher) {
    console.error('Установите Python 3.11 или новее и повторите npm start.');
    process.exit(1);
  }
  console.log('Создаём окружение .venv…');
  run(...launcher, '-m', 'venv', '.venv');
}

console.log('Проверяем зависимости сервера…');
run(python, '-m', 'pip', 'install', '--disable-pip-version-check', '--quiet', '-r', 'requirements.txt');
await import('./build.mjs');
run(python, '-m', 'backend');
