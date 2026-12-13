def create_basic_js_code(parameters):
    code_description = parameters.get("code_description", "a basic example")
    
    if "hello world" in code_description.lower():
        code = "console.log('Hola, mundo!');"
        return f"Código JavaScript básico para '{code_description}':\n\n```javascript\n{code}\n```"
    else:
        code = "// Código JavaScript para " + code_description + "\nvar ejemplo = 'Esto es un ejemplo';\nconsole.log(ejemplo);"
        return f"Código JavaScript básico para '{code_description}':\n\n```javascript\n{code}\n```"