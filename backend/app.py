from flask import Flask, request, jsonify
from flask_cors import CORS
import psycopg2
import psycopg2.pool as pg_pool
import redis
import os
import json
import time
import logging
from werkzeug.exceptions import HTTPException

app = Flask(__name__)

# Configure CORS (restrict in production via CORS_ORIGINS env, comma-separated)
_cors_origins = os.getenv('CORS_ORIGINS', '*')
if _cors_origins == '*':
    CORS(app, resources={r"/*": {"origins": "*"}})
else:
    _origins_list = [o.strip() for o in _cors_origins.split(',') if o.strip()]
    CORS(app, resources={r"/*": {"origins": _origins_list}})

# Logging
logging.basicConfig(level=logging.INFO)

# Request size limit (1 MB)
app.config['MAX_CONTENT_LENGTH'] = int(os.getenv('MAX_CONTENT_LENGTH', 1 * 1024 * 1024))

# Database connection (pooled)
DB_HOST = os.getenv('DB_HOST', 'db')
DB_NAME = os.getenv('DB_NAME', 'taskdb')
DB_USER = os.getenv('DB_USER', 'postgres')
DB_PASSWORD = os.getenv('DB_PASSWORD', 'postgres')
DB_PORT = int(os.getenv('DB_PORT', '5432'))
DB_MIN_CONN = int(os.getenv('DB_MIN_CONN', '1'))
DB_MAX_CONN = int(os.getenv('DB_MAX_CONN', '10'))

_db_pool = None

def _init_db_pool_with_retry(retries: int = 30, delay: float = 1.0):
    global _db_pool
    for attempt in range(1, retries + 1):
        try:
            _db_pool = pg_pool.SimpleConnectionPool(
                DB_MIN_CONN,
                DB_MAX_CONN,
                host=DB_HOST,
                port=DB_PORT,
                database=DB_NAME,
                user=DB_USER,
                password=DB_PASSWORD,
            )
            app.logger.info("DB pool initialized")
            return
        except Exception as e:
            app.logger.warning(f"DB pool init failed (attempt {attempt}/{retries}): {e}")
            time.sleep(delay)
    # If still not available, propagate error for visibility
    raise RuntimeError("Failed to initialize DB pool after retries")

def get_db_connection():
    if _db_pool is None:
        _init_db_pool_with_retry()
    return _db_pool.getconn()

def release_db_connection(conn):
    if _db_pool and conn:
        _db_pool.putconn(conn)

# Redis connection
redis_client = redis.Redis(
    host=os.getenv('REDIS_HOST', 'redis'),
    port=int(os.getenv('REDIS_PORT', '6379')),
    decode_responses=True
)

# Initialize database (idempotent)
def init_db():
    conn = None
    try:
        conn = get_db_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute('''
                    CREATE TABLE IF NOT EXISTS tasks (
                        id SERIAL PRIMARY KEY,
                        title VARCHAR(200) NOT NULL,
                        completed BOOLEAN DEFAULT FALSE,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    )
                ''')
    finally:
        release_db_connection(conn)

@app.route('/health', methods=['GET'])
def health():
    # Check DB and Redis connectivity
    db_ok = False
    rds_ok = False
    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute('SELECT 1')
            _ = cur.fetchone()
        db_ok = True
    except Exception as e:
        app.logger.warning(f"DB healthcheck failed: {e}")
    finally:
        release_db_connection(conn)

    try:
        rds_ok = bool(redis_client.ping())
    except Exception as e:
        app.logger.warning(f"Redis healthcheck failed: {e}")

    status_ok = db_ok and rds_ok
    return jsonify({'status': 'healthy' if status_ok else 'degraded', 'db': db_ok, 'redis': rds_ok}), (200 if status_ok else 503)

# Quiet 404s and provide a simple root response
@app.route('/', methods=['GET'])
def root():
    return jsonify({'service': 'task-backend', 'status': 'ok'}), 200

@app.route('/favicon.ico', methods=['GET'])
def favicon():
    return ('', 204)

# Consistent JSON errors
@app.errorhandler(404)
def _err_404(_):
    return jsonify({'error': 'Not found'}), 404

@app.errorhandler(405)
def _err_405(_):
    return jsonify({'error': 'Method not allowed'}), 405

@app.errorhandler(Exception)
def _err_500(e):
    if isinstance(e, HTTPException):
        return e
    app.logger.exception("Unhandled server error")
    return jsonify({'error': 'Internal server error'}), 500

@app.route('/tasks', methods=['GET'])
def get_tasks():
    # Try to get from cache first
    try:
        cached_tasks = redis_client.get('tasks')
        if cached_tasks:
            return jsonify(json.loads(cached_tasks)), 200
    except Exception:
        # cache miss or redis issue — continue to DB
        pass

    conn = None
    try:
        conn = get_db_connection()
        with conn.cursor() as cur:
            cur.execute('SELECT id, title, completed, created_at FROM tasks ORDER BY id DESC')
            tasks = cur.fetchall()
        tasks_list = [
            {
                'id': task[0],
                'title': task[1],
                'completed': task[2],
                'created_at': str(task[3])
            }
            for task in tasks
        ]
        # Cache the results for 60 seconds (best-effort)
        try:
            redis_client.setex('tasks', 60, json.dumps(tasks_list))
        except Exception:
            pass
        return jsonify(tasks_list), 200
    except Exception as e:
        app.logger.exception(f"Error fetching tasks: {e}")
        return jsonify({'error': 'Failed to fetch tasks'}), 500
    finally:
        release_db_connection(conn)

@app.route('/tasks', methods=['POST'])
def create_task():
    if not request.is_json:
        return jsonify({'error': 'Content-Type must be application/json'}), 415
    data = request.get_json(silent=True) or {}
    title = (data.get('title') or '').strip()

    if not title:
        return jsonify({'error': 'Title is required'}), 400
    if len(title) > 200:
        return jsonify({'error': 'Title must be at most 200 characters'}), 400

    conn = None
    try:
        conn = get_db_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute('INSERT INTO tasks (title) VALUES (%s) RETURNING id', (title,))
                task_id = cur.fetchone()[0]
        # Invalidate cache
        try:
            redis_client.delete('tasks')
        except Exception:
            pass
        return jsonify({'id': task_id, 'title': title, 'completed': False}), 201
    except Exception as e:
        app.logger.exception(f"Error adding task: {e}")
        return jsonify({'error': 'Failed to add task'}), 500
    finally:
        release_db_connection(conn)

@app.route('/tasks/<int:task_id>', methods=['PUT'])
def update_task(task_id):
    if not request.is_json:
        return jsonify({'error': 'Content-Type must be application/json'}), 415
    data = request.get_json(silent=True) or {}
    if 'completed' not in data or not isinstance(data.get('completed'), bool):
        return jsonify({'error': 'Field "completed" (boolean) is required'}), 400

    completed = data['completed']

    conn = None
    try:
        conn = get_db_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute('UPDATE tasks SET completed = %s WHERE id = %s', (completed, task_id))
        try:
            redis_client.delete('tasks')
        except Exception:
            pass
        return jsonify({'success': True}), 200
    except Exception as e:
        app.logger.exception(f"Error updating task: {e}")
        return jsonify({'error': 'Failed to update task'}), 500
    finally:
        release_db_connection(conn)

@app.route('/tasks/<int:task_id>', methods=['DELETE'])
def delete_task(task_id):
    conn = None
    try:
        conn = get_db_connection()
        with conn:
            with conn.cursor() as cur:
                cur.execute('DELETE FROM tasks WHERE id = %s', (task_id,))
        try:
            redis_client.delete('tasks')
        except Exception:
            pass
        return jsonify({'success': True}), 200
    except Exception as e:
        app.logger.exception(f"Error deleting task: {e}")
        return jsonify({'error': 'Failed to delete task'}), 500
    finally:
        release_db_connection(conn)

if __name__ == '__main__':
    # Ensure DB pool is ready and schema exists when running with the dev server
    _init_db_pool_with_retry()
    init_db()
    debug_flag = str(os.getenv('FLASK_DEBUG', '')).lower() in ('1', 'true', 'yes')
    port = int(os.getenv('PORT', '5000'))
    app.run(host='0.0.0.0', port=port, debug=debug_flag)
