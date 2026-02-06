from flask import Flask, request, render_template, send_file, redirect, url_for, flash, jsonify, session
import os
import sys
import hashlib
import json
from werkzeug.utils import secure_filename
import socket
from datetime import datetime

# 获取exe运行时的实际路径
def get_base_path():
    """获取程序的真实路径（兼容exe和普通运行）"""
    if getattr(sys, 'frozen', False):
        # 如果是打包后的exe，使用exe所在目录
        base_path = os.path.dirname(sys.executable)
    else:
        # 如果是开发环境，使用当前文件所在目录
        base_path = os.path.dirname(os.path.abspath(__file__))
    return base_path

BASE_PATH = get_base_path()

app = Flask(__name__)
app.config['SECRET_KEY'] = 'your-secret-key-here'
app.config['UPLOAD_FOLDER'] = os.path.join(BASE_PATH, 'uploads')
app.config['CHUNK_FOLDER'] = os.path.join(BASE_PATH, 'chunks')
app.config['MAX_CONTENT_LENGTH'] = 100 * 1024 * 1024  # 单个请求限制为100MB

# 确保上传目录和分块目录存在
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs(app.config['CHUNK_FOLDER'], exist_ok=True)

# 分块上传配置
CHUNK_SIZE = 5 * 1024 * 1024  # 5MB 每块

def get_client_ip():
    """获取客户端的真实IPv4地址"""
    if request.headers.get('X-Forwarded-For'):
        ip = request.headers.get('X-Forwarded-For').split(',')[0]
    else:
        ip = request.remote_addr
    
    try:
        socket.inet_pton(socket.AF_INET, ip)
        return ip
    except socket.error:
        try:
            hostname = socket.gethostbyaddr(ip)[0]
            ipv4 = socket.gethostbyname(hostname)
            return ipv4
        except:
            return ip

def log_activity(action, filename, ip_address):
    """记录用户活动日志"""
    timestamp = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    log_entry = f"{timestamp} - IP: {ip_address} - {action}: {filename}\n"
    
    # 使用绝对路径保存日志
    log_path = os.path.join(BASE_PATH, 'activity.log')
    
    with open(log_path, 'a', encoding='utf-8') as log_file:
        log_file.write(log_entry)

def calculate_file_hash(file_path):
    """计算文件的MD5哈希值"""
    md5_hash = hashlib.md5()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(4096), b""):
            md5_hash.update(chunk)
    return md5_hash.hexdigest()

@app.errorhandler(413)
def request_entity_too_large(error):
    """处理文件过大错误"""
    max_size_mb = app.config['MAX_CONTENT_LENGTH'] // (1024 * 1024)
    return jsonify({
        'success': False,
        'message': f'文件太大！单个请求最大允许 {max_size_mb}MB'
    }), 413

@app.route('/')
def index():
    """主页显示上传表单和文件列表"""
    files = []
    for filename in os.listdir(app.config['UPLOAD_FOLDER']):
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        if os.path.isfile(filepath):
            size_bytes = os.path.getsize(filepath)
            if size_bytes < 1024:
                size_str = f"{size_bytes} B"
            elif size_bytes < 1024 * 1024:
                size_str = f"{size_bytes/1024:.1f} KB"
            else:
                size_str = f"{size_bytes/(1024*1024):.1f} MB"
            
            files.append({
                'name': filename,
                'size': size_str,
                'size_bytes': size_bytes,
                'upload_time': datetime.fromtimestamp(os.path.getctime(filepath)).strftime('%Y-%m-%d %H:%M:%S')
            })
    
    client_ip = get_client_ip()
    
    return render_template('index.html', files=files, client_ip=client_ip)

@app.route('/api/upload/init', methods=['POST'])
def init_upload():
    """初始化分块上传"""
    try:
        data = request.get_json()
        filename = secure_filename(data.get('filename', ''))
        total_size = int(data.get('total_size', 0))
        total_chunks = int(data.get('total_chunks', 0))
        file_hash = data.get('file_hash', '')
        
        if not filename:
            return jsonify({'success': False, 'message': '文件名不能为空'}), 400
        
        # 生成唯一的文件标识符
        upload_id = hashlib.md5(f"{filename}_{total_size}_{datetime.now().timestamp()}".encode()).hexdigest()
        
        # 创建分块目录
        chunk_dir = os.path.join(app.config['CHUNK_FOLDER'], upload_id)
        os.makedirs(chunk_dir, exist_ok=True)
        
        # 保存上传信息
        upload_info = {
            'filename': filename,
            'original_filename': filename,
            'total_size': total_size,
            'total_chunks': total_chunks,
            'uploaded_chunks': 0,
            'chunk_dir': chunk_dir,
            'file_hash': file_hash,
            'created_at': datetime.now().isoformat(),
            'client_ip': get_client_ip()
        }
        
        with open(os.path.join(chunk_dir, 'info.json'), 'w') as f:
            json.dump(upload_info, f)
        
        return jsonify({
            'success': True,
            'upload_id': upload_id,
            'chunk_size': CHUNK_SIZE
        })
        
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/upload/chunk', methods=['POST'])
def upload_chunk():
    """上传文件块"""
    try:
        upload_id = request.form.get('upload_id')
        chunk_index = int(request.form.get('chunk_index', 0))
        total_chunks = int(request.form.get('total_chunks', 0))
        
        if not upload_id or 'chunk' not in request.files:
            return jsonify({'success': False, 'message': '参数错误'}), 400
        
        # 检查上传信息
        info_path = os.path.join(app.config['CHUNK_FOLDER'], upload_id, 'info.json')
        if not os.path.exists(info_path):
            return jsonify({'success': False, 'message': '上传会话不存在'}), 404
        
        with open(info_path, 'r') as f:
            upload_info = json.load(f)
        
        # 保存文件块
        chunk_file = request.files['chunk']
        chunk_filename = f"chunk_{chunk_index:06d}"
        chunk_path = os.path.join(upload_info['chunk_dir'], chunk_filename)
        chunk_file.save(chunk_path)
        
        # 更新上传信息
        upload_info['uploaded_chunks'] += 1
        
        with open(info_path, 'w') as f:
            json.dump(upload_info, f)
        
        # 记录活动
        log_activity('UPLOAD_CHUNK', f"{upload_info['filename']} - chunk {chunk_index}", get_client_ip())
        
        # 如果是最后一个块，触发合并
        if chunk_index == total_chunks - 1:
            return jsonify({
                'success': True,
                'message': '所有块上传完成',
                'complete': True,
                'uploaded_chunks': upload_info['uploaded_chunks']
            })
        
        return jsonify({
            'success': True,
            'message': '块上传成功',
            'complete': False,
            'uploaded_chunks': upload_info['uploaded_chunks']
        })
        
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/upload/merge', methods=['POST'])
def merge_chunks():
    """合并所有文件块"""
    try:
        data = request.get_json()
        upload_id = data.get('upload_id')
        
        if not upload_id:
            return jsonify({'success': False, 'message': '参数错误'}), 400
        
        info_path = os.path.join(app.config['CHUNK_FOLDER'], upload_id, 'info.json')
        if not os.path.exists(info_path):
            return jsonify({'success': False, 'message': '上传会话不存在'}), 404
        
        with open(info_path, 'r') as f:
            upload_info = json.load(f)
        
        # 检查是否所有块都已上传
        uploaded_chunks = upload_info['uploaded_chunks']
        total_chunks = upload_info['total_chunks']
        
        if uploaded_chunks < total_chunks:
            return jsonify({
                'success': False, 
                'message': f'块不完整 ({uploaded_chunks}/{total_chunks})',
                'uploaded_chunks': uploaded_chunks,
                'total_chunks': total_chunks
            }), 400
        
        # 生成最终文件名（避免冲突）
        filename = upload_info['filename']
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
        
        counter = 1
        original_filename = filename
        while os.path.exists(filepath):
            name, ext = os.path.splitext(original_filename)
            filename = f"{name}_{counter}{ext}"
            filepath = os.path.join(app.config['UPLOAD_FOLDER'], filename)
            counter += 1
        
        # 合并所有块
        with open(filepath, 'wb') as output_file:
            for i in range(total_chunks):
                chunk_path = os.path.join(upload_info['chunk_dir'], f"chunk_{i:06d}")
                with open(chunk_path, 'rb') as chunk_file:
                    output_file.write(chunk_file.read())
        
        # 验证文件大小
        final_size = os.path.getsize(filepath)
        if final_size != upload_info['total_size']:
            os.remove(filepath)
            return jsonify({'success': False, 'message': '文件大小不匹配'}), 400
        
        # 验证文件哈希（如果提供了）
        if upload_info.get('file_hash'):
            file_hash = calculate_file_hash(filepath)
            if file_hash != upload_info['file_hash']:
                os.remove(filepath)
                return jsonify({'success': False, 'message': '文件哈希不匹配'}), 400
        
        # 清理临时文件
        import shutil
        shutil.rmtree(upload_info['chunk_dir'])
        
        # 记录上传活动
        client_ip = get_client_ip()
        log_activity('UPLOAD', filename, client_ip)
        
        return jsonify({
            'success': True,
            'message': '文件上传完成',
            'filename': filename,
            'filepath': f"/download/{filename}",
            'size': final_size
        })
        
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/upload/status/<upload_id>', methods=['GET'])
def get_upload_status(upload_id):
    """获取上传状态"""
    try:
        info_path = os.path.join(app.config['CHUNK_FOLDER'], upload_id, 'info.json')
        if not os.path.exists(info_path):
            return jsonify({'success': False, 'message': '上传会话不存在'}), 404
        
        with open(info_path, 'r') as f:
            upload_info = json.load(f)
        
        # 获取已上传的块列表
        chunk_dir = upload_info['chunk_dir']
        uploaded_chunks = []
        if os.path.exists(chunk_dir):
            for fname in os.listdir(chunk_dir):
                if fname.startswith('chunk_'):
                    chunk_num = int(fname.split('_')[1])
                    uploaded_chunks.append(chunk_num)
        
        return jsonify({
            'success': True,
            'upload_info': upload_info,
            'uploaded_chunks': uploaded_chunks,
            'progress': upload_info['uploaded_chunks'] / upload_info['total_chunks'] * 100
        })
        
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/upload/cancel', methods=['POST'])
def cancel_upload():
    """取消上传并清理临时文件"""
    try:
        data = request.get_json()
        upload_id = data.get('upload_id')
        
        if not upload_id:
            return jsonify({'success': False, 'message': '参数错误'}), 400
        
        chunk_dir = os.path.join(app.config['CHUNK_FOLDER'], upload_id)
        if os.path.exists(chunk_dir):
            import shutil
            shutil.rmtree(chunk_dir)
            
            # 记录取消活动
            log_activity('CANCEL_UPLOAD', upload_id, get_client_ip())
            
            return jsonify({'success': True, 'message': '上传已取消'})
        else:
            return jsonify({'success': False, 'message': '上传会话不存在'}), 404
            
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/download/<filename>')
def download_file(filename):
    """处理文件下载"""
    try:
        # 使用绝对路径
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], secure_filename(filename))
        
        # 调试信息（生产环境中可以去掉）
        # print(f"尝试访问文件: {filepath}")
        # print(f"文件是否存在: {os.path.exists(filepath)}")
        
        if not os.path.exists(filepath):
            flash('文件不存在')
            return redirect(url_for('index'))
        
        # 记录下载活动
        client_ip = get_client_ip()
        log_activity('DOWNLOAD', filename, client_ip)
        
        # 确保文件可读
        if not os.access(filepath, os.R_OK):
            flash('文件无法访问')
            return redirect(url_for('index'))
        
        # 发送文件，添加attachment下载提示
        return send_file(
            filepath,
            as_attachment=True,
            download_name=filename
        )
    
    except Exception as e:
        flash(f'下载失败: {str(e)}')
        return redirect(url_for('index'))

@app.route('/delete/<filename>')
def delete_file(filename):
    """删除文件"""
    try:
        filepath = os.path.join(app.config['UPLOAD_FOLDER'], secure_filename(filename))
        
        if os.path.exists(filepath):
            os.remove(filepath)
            
            # 记录删除活动
            client_ip = get_client_ip()
            log_activity('DELETE', filename, client_ip)
            
            flash(f'文件 {filename} 已删除')
        else:
            flash('文件不存在')
    
    except Exception as e:
        flash(f'删除失败: {str(e)}')
    
    return redirect(url_for('index'))

@app.route('/ip')
def show_ip():
    """显示客户端IP信息"""
    client_ip = get_client_ip()
    return f'''
    <h1>客户端IP信息</h1>
    <p>你的IPv4地址是: <strong>{client_ip}</strong></p>
    <p><a href="{url_for('index')}">返回首页</a></p>
    '''

if __name__ == '__main__':
    # 创建日志文件
    log_path = os.path.join(BASE_PATH, 'activity.log')
    if not os.path.exists('activity.log'):
        open('activity.log', 'w').close()
    
    print("分块上传服务器已启动")
    print(f"上传目录: {app.config['UPLOAD_FOLDER']}")
    print(f"分块大小: {CHUNK_SIZE // (1024*1024)}MB")
    print(f"临时目录: {app.config['CHUNK_FOLDER']}")
    
    # 运行服务器，监听所有接口
    app.run(host='0.0.0.0', port=5000, debug=True, use_reloader=False)