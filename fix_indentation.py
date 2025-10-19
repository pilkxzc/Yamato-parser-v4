#!/usr/bin/env python3
"""
Скрипт для виправлення відступів у функції _process_one_discord_message
"""

def fix_indentation():
    with open('main.py', 'r', encoding='utf-8') as f:
        lines = f.readlines()
    
    # Знаходимо початок і кінець функції _process_one_discord_message
    start_line = None
    end_line = None
    in_function = False
    function_indent_level = None
    
    for i, line in enumerate(lines):
        if 'async def _process_one_discord_message' in line:
            start_line = i
            in_function = True
            function_indent_level = len(line) - len(line.lstrip())
            print(f"Знайдено початок функції на лінії {i+1}")
        elif in_function and line.strip() and not line.startswith(' ') and not line.startswith('\t'):
            # Знайшли кінець функції (наступна функція або клас)
            if line.startswith('async def ') or line.startswith('def ') or line.startswith('class ') or line.startswith('@'):
                end_line = i
                print(f"Знайдено кінець функції на лінії {i+1}")
                break
    
    if start_line is None:
        print("Функція _process_one_discord_message не знайдена!")
        return
    
    if end_line is None:
        end_line = len(lines)
        print(f"Використовуємо кінець файлу як кінець функції: лінія {end_line}")
    
    # Знаходимо лінію з try:
    try_line = None
    for i in range(start_line, end_line):
        if lines[i].strip() == 'try:':
            try_line = i
            break
    
    if try_line is None:
        print("try блок не знайдено!")
        return
    
    print(f"Знайдено try блок на лінії {try_line+1}")
    
    # Знаходимо лінію з except
    except_line = None
    for i in range(try_line, end_line):
        if 'except Exception as e:' in lines[i]:
            except_line = i
            break
    
    if except_line is None:
        print("except блок не знайдено!")
        return
    
    print(f"Знайдено except блок на лінії {except_line+1}")
    
    # Виправляємо відступи між try і except
    for i in range(try_line + 1, except_line):
        line = lines[i]
        if line.strip():  # Не пустий рядок
            # Визначаємо поточний рівень відступу
            current_indent = len(line) - len(line.lstrip())
            # Мінімальний відступ має бути 8 пробілів (2 рівні функції)
            if current_indent < 8:
                # Додаємо 4 пробіли до поточного відступу
                lines[i] = '    ' + line
                print(f"Виправлено відступ на лінії {i+1}")
    
    # Записуємо виправлений файл
    with open('main.py', 'w', encoding='utf-8') as f:
        f.writelines(lines)
    
    print("Відступи виправлено!")

if __name__ == '__main__':
    fix_indentation()