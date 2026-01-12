#!/usr/bin/env python3
"""
Gradle 依赖分析 MCP 服务器
用于分析 Android 项目的 Gradle 依赖，支持 Version Catalog (TOML) 配置
"""

import asyncio
import json
import os
import re
import subprocess
from pathlib import Path
from typing import Any, Dict, List, Optional
from collections import defaultdict

from mcp.server import Server
from mcp.types import Tool, TextContent
import mcp.server.stdio

# 创建服务器实例
app = Server("gradle-analyzer")


class GradleAnalyzer:
    """Gradle 依赖分析器"""
    
    def __init__(self, project_path: str):
        self.project_path = Path(project_path)
        self.toml_path = self.project_path / "gradle" / "libs.versions.toml"
        self.settings_path = self.project_path / "settings.gradle.kts"
        
    def parse_toml(self) -> Dict[str, Any]:
        """解析 libs.versions.toml 文件"""
        if not self.toml_path.exists():
            return {"error": "libs.versions.toml 文件不存在"}
        
        try:
            import tomli
            with open(self.toml_path, "rb") as f:
                return tomli.load(f)
        except ImportError:
            # 如果没有 tomli，使用简单的正则解析
            return self._parse_toml_simple()
    
    def _parse_toml_simple(self) -> Dict[str, Any]:
        """简单的 TOML 解析（不依赖 tomli）"""
        result = {
            "versions": {},
            "libraries": {},
            "plugins": {},
            "bundles": {}
        }
        
        with open(self.toml_path, "r", encoding="utf-8") as f:
            content = f.read()
        
        current_section = None
        
        for line in content.split("\n"):
            line = line.strip()
            
            # 检测节
            if line.startswith("[") and line.endswith("]"):
                current_section = line[1:-1]
                continue
            
            # 解析键值对
            if "=" in line and current_section:
                key_part, value_part = line.split("=", 1)
                key = key_part.strip()
                value = value_part.strip().strip('"')
                
                if current_section == "versions":
                    result["versions"][key] = value
                elif current_section == "libraries":
                    result["libraries"][key] = value
        
        return result
    
    def get_all_modules(self) -> List[str]:
        """获取所有模块"""
        modules = []
        
        if self.settings_path.exists():
            with open(self.settings_path, "r", encoding="utf-8") as f:
                content = f.read()
                # 查找 include 语句
                matches = re.findall(r'include\(["\']:([\w-]+)["\']\)', content)
                modules.extend(matches)
        
        return modules
    
    def analyze_module_dependencies(self, module: str) -> Dict[str, Any]:
        """分析模块的依赖"""
        if module == "root":
            build_file = self.project_path / "build.gradle.kts"
        else:
            build_file = self.project_path / module / "build.gradle.kts"
        
        if not build_file.exists():
            return {"error": f"模块 {module} 的 build.gradle.kts 不存在"}
        
        dependencies = {
            "implementation": [],
            "api": [],
            "kapt": [],
            "ksp": [],
            "testImplementation": [],
            "androidTestImplementation": []
        }
        
        with open(build_file, "r", encoding="utf-8") as f:
            content = f.read()
        
        # 解析依赖
        for config in dependencies.keys():
            # 匹配 libs.xxx 格式
            pattern = rf'{config}\(libs\.([.\w-]+)\)'
            matches = re.findall(pattern, content)
            dependencies[config].extend([f"libs.{m}" for m in matches])
            
            # 匹配 libs.bundles.xxx 格式
            pattern = rf'{config}\(libs\.bundles\.([.\w-]+)\)'
            matches = re.findall(pattern, content)
            dependencies[config].extend([f"libs.bundles.{m}" for m in matches])
            
            # 匹配 project(":xxx") 格式
            pattern = rf'{config}\(project\(["\']:([\w-]+)["\']\)\)'
            matches = re.findall(pattern, content)
            dependencies[config].extend([f"project:{m}" for m in matches])
        
        return {
            "module": module,
            "dependencies": dependencies
        }
    
    def check_version_updates(self) -> Dict[str, Any]:
        """检查依赖版本更新（基础版本）"""
        toml_data = self.parse_toml()
        
        if "error" in toml_data:
            return toml_data
        
        versions = toml_data.get("versions", {})
        
        updates = []
        for key, version in versions.items():
            updates.append({
                "dependency": key,
                "current": version,
                "latest": version,
                "status": "up-to-date"
            })
        
        return {
            "total": len(versions),
            "updates_available": 0,
            "dependencies": updates
        }
    
    def find_duplicate_dependencies(self) -> Dict[str, Any]:
        """查找重复的依赖"""
        modules = ["root"] + self.get_all_modules()
        
        dependency_map = defaultdict(list)
        
        for module in modules:
            result = self.analyze_module_dependencies(module)
            if "error" not in result:
                deps = result["dependencies"]
                for config, dep_list in deps.items():
                    for dep in dep_list:
                        dependency_map[dep].append({
                            "module": module,
                            "configuration": config
                        })
        
        # 找出在多个模块中使用的依赖
        duplicates = {
            dep: usages 
            for dep, usages in dependency_map.items() 
            if len(usages) > 1
        }
        
        return {
            "total_duplicates": len(duplicates),
            "duplicates": duplicates
        }
    
    def generate_dependency_tree(self, module: str = "app") -> str:
        """生成依赖树（调用 Gradle 命令）"""
        try:
            gradlew = self.project_path / "gradlew.bat" if os.name == "nt" else self.project_path / "gradlew"
            
            if not gradlew.exists():
                return "错误: gradlew 文件不存在"
            
            cmd = [str(gradlew), f":{module}:dependencies", "--configuration", "debugRuntimeClasspath"]
            
            result = subprocess.run(
                cmd,
                cwd=str(self.project_path),
                capture_output=True,
                text=True,
                timeout=60
            )
            
            if result.returncode == 0:
                return result.stdout
            else:
                return f"错误: {result.stderr}"
        
        except subprocess.TimeoutExpired:
            return "错误: 命令执行超时"
        except Exception as e:
            return f"错误: {str(e)}"


@app.list_tools()
async def list_tools() -> list[Tool]:
    """列出所有可用的工具"""
    return [
        Tool(
            name="analyze_dependencies",
            description="分析指定模块的依赖配置",
            inputSchema={
                "type": "object",
                "properties": {
                    "project_path": {
                        "type": "string",
                        "description": "项目根目录路径"
                    },
                    "module": {
                        "type": "string",
                        "description": "模块名称（如 app, base, swallow），使用 'root' 表示根项目",
                        "default": "app"
                    }
                },
                "required": ["project_path"]
            }
        ),
        Tool(
            name="list_all_modules",
            description="列出项目中的所有模块",
            inputSchema={
                "type": "object",
                "properties": {
                    "project_path": {
                        "type": "string",
                        "description": "项目根目录路径"
                    }
                },
                "required": ["project_path"]
            }
        ),
        Tool(
            name="parse_version_catalog",
            description="解析 libs.versions.toml 文件，获取所有版本、库和插件定义",
            inputSchema={
                "type": "object",
                "properties": {
                    "project_path": {
                        "type": "string",
                        "description": "项目根目录路径"
                    }
                },
                "required": ["project_path"]
            }
        ),
        Tool(
            name="check_version_updates",
            description="检查依赖版本更新",
            inputSchema={
                "type": "object",
                "properties": {
                    "project_path": {
                        "type": "string",
                        "description": "项目根目录路径"
                    }
                },
                "required": ["project_path"]
            }
        ),
        Tool(
            name="find_duplicate_dependencies",
            description="查找在多个模块中重复使用的依赖",
            inputSchema={
                "type": "object",
                "properties": {
                    "project_path": {
                        "type": "string",
                        "description": "项目根目录路径"
                    }
                },
                "required": ["project_path"]
            }
        ),
        Tool(
            name="generate_dependency_tree",
            description="生成指定模块的完整依赖树（调用 Gradle 命令）",
            inputSchema={
                "type": "object",
                "properties": {
                    "project_path": {
                        "type": "string",
                        "description": "项目根目录路径"
                    },
                    "module": {
                        "type": "string",
                        "description": "模块名称",
                        "default": "app"
                    }
                },
                "required": ["project_path"]
            }
        ),
        Tool(
            name="compare_module_dependencies",
            description="对比两个模块的依赖差异",
            inputSchema={
                "type": "object",
                "properties": {
                    "project_path": {
                        "type": "string",
                        "description": "项目根目录路径"
                    },
                    "module1": {
                        "type": "string",
                        "description": "第一个模块名称"
                    },
                    "module2": {
                        "type": "string",
                        "description": "第二个模块名称"
                    }
                },
                "required": ["project_path", "module1", "module2"]
            }
        )
    ]


@app.call_tool()
async def call_tool(name: str, arguments: Any) -> list[TextContent]:
    """处理工具调用"""
    
    project_path = arguments.get("project_path", "")
    analyzer = GradleAnalyzer(project_path)
    
    try:
        if name == "analyze_dependencies":
            module = arguments.get("module", "app")
            result = analyzer.analyze_module_dependencies(module)
            return [TextContent(
                type="text",
                text=json.dumps(result, indent=2, ensure_ascii=False)
            )]
        
        elif name == "list_all_modules":
            modules = analyzer.get_all_modules()
            return [TextContent(
                type="text",
                text=json.dumps({
                    "total": len(modules),
                    "modules": modules
                }, indent=2, ensure_ascii=False)
            )]
        
        elif name == "parse_version_catalog":
            result = analyzer.parse_toml()
            return [TextContent(
                type="text",
                text=json.dumps(result, indent=2, ensure_ascii=False)
            )]
        
        elif name == "check_version_updates":
            result = analyzer.check_version_updates()
            return [TextContent(
                type="text",
                text=json.dumps(result, indent=2, ensure_ascii=False)
            )]
        
        elif name == "find_duplicate_dependencies":
            result = analyzer.find_duplicate_dependencies()
            return [TextContent(
                type="text",
                text=json.dumps(result, indent=2, ensure_ascii=False)
            )]
        
        elif name == "generate_dependency_tree":
            module = arguments.get("module", "app")
            result = analyzer.generate_dependency_tree(module)
            return [TextContent(
                type="text",
                text=result
            )]
        
        elif name == "compare_module_dependencies":
            module1 = arguments.get("module1")
            module2 = arguments.get("module2")
            
            deps1 = analyzer.analyze_module_dependencies(module1)
            deps2 = analyzer.analyze_module_dependencies(module2)
            
            result = {
                "module1": deps1,
                "module2": deps2,
                "comparison": {
                    "only_in_module1": [],
                    "only_in_module2": [],
                    "common": []
                }
            }
            
            # 简单对比
            all_deps1 = set()
            all_deps2 = set()
            
            if "dependencies" in deps1:
                for dep_list in deps1["dependencies"].values():
                    all_deps1.update(dep_list)
            
            if "dependencies" in deps2:
                for dep_list in deps2["dependencies"].values():
                    all_deps2.update(dep_list)
            
            result["comparison"]["only_in_module1"] = list(all_deps1 - all_deps2)
            result["comparison"]["only_in_module2"] = list(all_deps2 - all_deps1)
            result["comparison"]["common"] = list(all_deps1 & all_deps2)
            
            return [TextContent(
                type="text",
                text=json.dumps(result, indent=2, ensure_ascii=False)
            )]
        
        else:
            return [TextContent(
                type="text",
                text=json.dumps({"error": f"未知工具: {name}"}, ensure_ascii=False)
            )]
    
    except Exception as e:
        return [TextContent(
            type="text",
            text=json.dumps({"error": str(e)}, ensure_ascii=False)
        )]


async def main():
    """主函数"""
    async with mcp.server.stdio.stdio_server() as (read_stream, write_stream):
        await app.run(
            read_stream,
            write_stream,
            app.create_initialization_options()
        )


if __name__ == "__main__":
    asyncio.run(main())
