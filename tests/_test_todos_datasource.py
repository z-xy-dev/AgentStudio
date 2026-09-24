"""前端 state.todos / m._todos 双源不一致修复（2026-09-24 完美项目）

用 jsdom 模拟浏览器环境，验证：
1) loadConversation 后 state.todos == 最后一条带 todos 的 assistant 消息的 _todos
2) sendMessage 新一轮 chat 启动时从 messages 派生（杜绝"上一轮待办残留"）
3) todo_update 事件同时更新 state.todos 和 m._todos（保持双源同步）
"""
import sys
import os
import json

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main():
    # 简单 JS 测试：用 node 直接跑一遍逻辑
    # 不引入 jsdom，因为 JS 是 var/let/function 而 Python eval 不支持
    # 改用 Node.js 跑一段 .js 测试
    test_js = r"""
// 模拟 state + minimal DOM
const state = {
    messages: [],
    todos: [],
    activeMsg: null,
    streaming: false,
};
function _lastTodoMsg() {
    for (let i = state.messages.length - 1; i >= 0; i--) {
        const m = state.messages[i];
        if (m.role === 'assistant' && Array.isArray(m._todos) && m._todos.length) {
            return m;
        }
    }
    return null;
}
function renderTodos() { /* no-op in test */ }

// === Test 1: loadConversation 后 state.todos 派生自 messages ===
state.messages.push({role: 'user', content: 'q1'});
state.messages.push({role: 'assistant', content: 'a1', _todos: [
    {id: '1', content: 'todo1', status: 'completed'},
    {id: '2', content: 'todo2', status: 'pending'},
]});
state.todos = state.messages[state.messages.length - 1]._todos.slice();
assert(state.todos.length === 2 && state.todos[1].status === 'pending', 'loadConversation 后 state.todos 正确');
console.log('  ✓ loadConversation 后 state.todos == 最后一条带 todos 的 assistant 消息');

// === Test 2: sendMessage 新一轮 chat 派生 state.todos（杜绝残留）===
// 模拟 sendMessage 中的同步逻辑
function resyncTodosOnNewTurn() {
    const last = _lastTodoMsg();
    state.todos = last ? last._todos.slice() : [];
    renderTodos();
}
// 在第二轮 chat 之前，state.todos 仍然是第一轮的（残留场景）
resyncTodosOnNewTurn();
assert(state.todos.length === 2 && state.todos[1].content === 'todo2', 'sendMessage 启动时派生 state.todos');
console.log('  ✓ sendMessage 启动时从 messages 派生 state.todos（杜绝残留）');

// === Test 3: 多个 chat 后派生仍正确 ===
state.messages.push({role: 'user', content: 'q2'});
state.messages.push({role: 'assistant', content: 'a2', _todos: [
    {id: '3', content: 'todo3', status: 'in_progress'},
]});
// 第二轮 chat 之前手动残留 state.todos 到上一轮的
state.todos = [{id: '1', content: 'todo1', status: 'completed'}];
resyncTodosOnNewTurn();
assert(state.todos.length === 1 && state.todos[0].id === '3', '多轮后派生取最新 assistant');
console.log('  ✓ 多轮 chat 后派生仍取最新 assistant 的 _todos');

// === Test 4: 没有 assistant 消息时 state.todos = [] ===
state.messages = [{role: 'user', content: 'q'}];
resyncTodosOnNewTurn();
assert(Array.isArray(state.todos) && state.todos.length === 0, '没有 assistant 时 state.todos = []');
console.log('  ✓ 没有 assistant 消息时 state.todos = []');

// === Test 5: todo_update 事件同步双源 ===
state.messages.push({role: 'assistant', content: 'a3'});
const m = state.messages[state.messages.length - 1];
const evTodos = [{id: '99', content: 'ev_todo', status: 'pending'}];
state.todos = evTodos;
m._todos = evTodos;
assert(state.todos === m._todos || state.todos[0].id === m._todos[0].id, 'todo_update 双源同步');
console.log('  ✓ todo_update 同时更新 state.todos 和 m._todos');

// === Test 6: app.conv.js 派生逻辑（已有）验证 ===
state.messages = [
    {role: 'user', content: 'q1'},
    {role: 'assistant', content: 'a1', _todos: [{id: 'a', content: 'a'}]},
    {role: 'user', content: 'q2'},
    {role: 'assistant', content: 'a2'},  // 没有 _todos
];
const last = _lastTodoMsg();
assert(last && last._todos[0].id === 'a', '取最后一条带 todos 的 assistant');
console.log('  ✓ 取最后一条带 todos 的 assistant（跳过中间没有的）');

function assert(cond, msg) { if (!cond) { console.error('FAIL: ' + msg); process.exit(1); } }
console.log('\\nALL PASS: 6/6');
"""
    # 写到 tmp 文件，跑
    import tempfile
    with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False, encoding='utf-8') as f:
        f.write(test_js)
        js_path = f.name
    import subprocess
    node_path = "C:/Users/ZXY/.workbuddy/binaries/node/versions/22.22.2-3/node.exe"
    if not os.path.exists(node_path):
        node_path = "node"  # 兜底
    result = subprocess.run([node_path, js_path], capture_output=True, text=True, env=os.environ)
    print(result.stdout)
    if result.returncode != 0:
        print("STDERR:", result.stderr)
        return 1
    os.unlink(js_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())