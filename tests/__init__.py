import os
import tempfile

# Tests must never read or write the developer's real settings.
os.environ["CODE_EXEC_CONFIG_DIR"] = tempfile.mkdtemp(prefix="code_exec-test-config-")
os.environ.pop("CODE_EXEC_MODE", None)
# Tests answer prompts through input(), never the arrow-key selector.
os.environ["CODE_EXEC_PLAIN"] = "1"
