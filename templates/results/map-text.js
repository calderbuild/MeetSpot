        function mapTextNode(text, style) {
            var node = document.createElement('div');
            node.style.cssText = style;
            node.textContent = text;
            return node;
        }
