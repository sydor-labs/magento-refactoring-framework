<?php
/**
 * Reads {"files": [...], "functions": [...], "classes": [...]} from stdin and prints comments,
 * class members and post-7.4 features of every file as JSON.
 */
error_reporting(E_ALL & ~E_DEPRECATED);
ini_set('memory_limit', '-1');

const CLASS_KINDS = ['T_CLASS' => 'class', 'T_INTERFACE' => 'interface', 'T_TRAIT' => 'trait', 'T_ENUM' => 'enum'];
const MODIFIERS = ['T_PUBLIC', 'T_PROTECTED', 'T_PRIVATE', 'T_STATIC', 'T_ABSTRACT', 'T_FINAL', 'T_VAR', 'T_READONLY'];
const NAMES = ['T_STRING', 'T_NAME_QUALIFIED', 'T_NAME_FULLY_QUALIFIED', 'T_NS_SEPARATOR'];

function readTokens(string $source): array
{
    $tokens = [];
    $line = 1;
    $offset = 0;
    foreach (token_get_all($source) as $token) {
        $text = is_array($token) ? $token[1] : $token;
        $name = is_array($token) ? token_name($token[0]) : $text;
        $tokens[] = ['name' => $name, 'text' => $text, 'line' => $line, 'offset' => $offset];
        $line += substr_count($text, "\n");
        $offset += strlen($text);
    }
    return $tokens;
}

class Inspector
{
    private $all;
    private $code = [];
    private $functions;
    private $classes;
    private $issues = [];
    private $members = [];

    public function __construct(string $source, array $functions, array $classes)
    {
        $this->all = readTokens($source);
        $this->functions = array_flip($functions);
        $this->classes = array_flip($classes);
        foreach ($this->all as $token) {
            if (!in_array($token['name'], ['T_WHITESPACE', 'T_COMMENT', 'T_DOC_COMMENT'], true)) {
                $this->code[] = $token;
            }
        }
    }

    public function run(): array
    {
        $this->findMembers();
        $this->findNewFeatures();
        $markup = [];
        $comments = [];
        foreach ($this->all as $token) {
            $end = $token['offset'] + strlen($token['text']);
            if ($token['name'] === 'T_INLINE_HTML') {
                $markup[] = [$token['offset'], $end];
            } elseif ($token['name'] === 'T_COMMENT' || $token['name'] === 'T_DOC_COMMENT') {
                $comments[] = [
                    'start' => $token['offset'],
                    'end' => $end,
                    'member' => $this->memberAt($token['offset']),
                ];
            }
        }
        return [
            'comments' => $comments,
            'markup' => $markup,
            'members' => $this->members,
            'issues' => $this->issues,
        ];
    }

    private function name(int $index): string
    {
        return $this->code[$index]['name'] ?? '';
    }

    private function memberAt(int $offset): string
    {
        foreach ($this->members as $member) {
            if ($member['kind'] !== 'class' && $offset < $member['end'] && $offset >= $member['previous_end']) {
                return $member['id'];
            }
        }
        foreach ($this->members as $member) {
            if ($member['kind'] === 'class' && $offset < $member['start']) {
                return $member['id'];
            }
        }
        return '';
    }

    private function findMembers(): void
    {
        $namespace = '';
        $stack = [];
        $depth = 0;
        $pending = null;
        $statement = 0;
        $previousEnd = 0;
        for ($i = 0, $count = count($this->code); $i < $count; $i++) {
            $name = $this->name($i);
            $class = $stack ? end($stack) : null;
            $atClassLevel = $class !== null && $depth === $class['depth'];
            if ($name === 'T_NAMESPACE' && $class === null) {
                $namespace = $this->join($i + 1, $this->find($i + 1, [';', '{']), '');
            } elseif (isset(CLASS_KINDS[$name]) && $this->name($i + 1) === 'T_STRING'
                && $this->name($i - 1) !== 'T_DOUBLE_COLON' && !$atClassLevel
            ) {
                $fqcn = ltrim($namespace . '\\' . $this->code[$i + 1]['text'], '\\');
                $open = $this->find($i, ['{']);
                $pending = $fqcn;
                $this->members[] = [
                    'id' => $fqcn, 'kind' => 'class', 'class' => $fqcn, 'visibility' => 'public',
                    'signature' => $this->join($statement, $open), 'hash' => '',
                    'start' => $this->code[$i]['offset'], 'end' => $this->code[$i]['offset'], 'previous_end' => 0,
                    'line' => $this->code[$i]['line'], 'type' => CLASS_KINDS[$name],
                ];
            } elseif ($atClassLevel && $name === 'T_FUNCTION') {
                $nameIndex = $this->isReference($i + 1) ? $i + 2 : $i + 1;
                $bodyStart = $this->find($i, ['{', ';']);
                $bodyEnd = $this->name($bodyStart) === '{' ? $this->matching($bodyStart) : $bodyStart;
                $this->addMember($class['name'], 'method', $this->code[$nameIndex]['text'] . '()', $statement, $bodyStart, $bodyEnd, $previousEnd);
                $previousEnd = $this->endOffset($bodyEnd);
                $i = $bodyEnd;
                $statement = $i + 1;
                continue;
            } elseif ($atClassLevel && $name === 'T_CONST') {
                $equals = $this->find($i, ['=']);
                $end = $this->find($i, [';']);
                $this->addMember($class['name'], 'const', $this->code[$equals - 1]['text'], $statement, $equals, $end, $previousEnd);
                $previousEnd = $this->endOffset($end);
                $i = $end;
                $statement = $i + 1;
                continue;
            } elseif ($atClassLevel && $name === 'T_VARIABLE') {
                $end = $this->find($i, [';', '{']);
                $this->flagUnion($statement, $i, 'property type');
                $this->addMember($class['name'], 'property', $this->code[$i]['text'], $statement, $i + 1, $end, $previousEnd);
                $previousEnd = $this->endOffset($end);
                $i = $this->name($end) === '{' ? $this->matching($end) : $end;
                $statement = $i + 1;
                continue;
            }
            if (in_array($name, ['{', 'T_CURLY_OPEN', 'T_DOLLAR_OPEN_CURLY_BRACES'], true)) {
                $depth++;
                if ($name === '{' && $pending !== null) {
                    $stack[] = ['name' => $pending, 'depth' => $depth];
                    $previousEnd = $this->code[$i]['offset'];
                    $pending = null;
                }
            } elseif ($name === '}') {
                if ($atClassLevel) {
                    array_pop($stack);
                }
                $depth--;
            }
            if (in_array($name, ['{', '}', ';', 'T_OPEN_TAG'], true)) {
                $statement = $i + 1;
            }
        }
    }

    private function addMember(string $class, string $kind, string $name, int $from, int $signatureEnd, int $end, int $previousEnd): void
    {
        $visibility = 'public';
        for ($i = $from; $i < $signatureEnd && in_array($this->name($i), MODIFIERS, true); $i++) {
            if (in_array($this->name($i), ['T_PROTECTED', 'T_PRIVATE'], true)) {
                $visibility = strtolower($this->code[$i]['text']);
            }
        }
        $this->members[] = [
            'id' => $class . '::' . $name, 'kind' => $kind, 'class' => $class, 'visibility' => $visibility,
            'signature' => $this->join($from, $signatureEnd),
            'hash' => sha1($this->join($signatureEnd, $end + 1)),
            'start' => $this->code[$from]['offset'], 'end' => $this->endOffset($end), 'previous_end' => $previousEnd,
            'line' => $this->code[$from]['line'], 'type' => $kind,
        ];
    }

    private function findNewFeatures(): void
    {
        $tokens = [
            'T_ENUM' => 'enum', 'T_READONLY' => 'readonly', 'T_ATTRIBUTE' => 'attribute',
            'T_NULLSAFE_OBJECT_OPERATOR' => 'nullsafe operator',
        ];
        foreach ($this->code as $i => $token) {
            $name = $token['name'];
            $previous = $this->name($i - 1);
            $next = $this->name($i + 1);
            if (isset($tokens[$name])) {
                $this->issue($i, $tokens[$name]);
            } elseif ($name === 'T_MATCH' && $next === '(' && $previous !== 'T_FUNCTION') {
                $this->issue($i, 'match expression');
            } elseif ($name === 'T_FUNCTION' || $name === 'T_FN') {
                $this->checkFunction($i);
            } elseif ($name === 'T_CATCH' && !$this->hasBetween($i, $this->find($i, [')']), 'T_VARIABLE')) {
                $this->issue($i, 'catch without variable');
            } elseif ($name === 'T_THROW' && !in_array($previous, [';', '{', '}', ':', ')', 'T_ELSE', 'T_OPEN_TAG'], true)) {
                $this->issue($i, 'throw expression');
            } elseif (in_array($name, NAMES, true)) {
                $this->checkName($i, $previous, $next);
            }
        }
    }

    private function checkName(int $i, string $previous, string $next): void
    {
        $text = ltrim($this->code[$i]['text'], '\\');
        $isMember = in_array($previous, ['T_OBJECT_OPERATOR', 'T_NULLSAFE_OBJECT_OPERATOR', 'T_DOUBLE_COLON', 'T_FUNCTION', 'T_CONST'], true);
        if ($isMember) {
            return;
        }
        if ($next === '(' && isset($this->functions[strtolower($text)]) && $previous !== 'T_NEW') {
            $this->issue($i, "function $text()");
        } elseif (isset($this->classes[$text]) && ($next !== '(' || $previous === 'T_NEW')
            && !in_array($previous, ['T_CLASS', 'T_INTERFACE', 'T_TRAIT', 'T_NAMESPACE'], true)
        ) {
            $this->issue($i, "class $text");
        } elseif ($next === ':' && in_array($previous, ['(', ','], true) && $this->name($i + 2) !== ':') {
            $this->issue($i, 'named argument');
        }
    }

    private function checkFunction(int $i): void
    {
        $open = $this->find($i, ['(']);
        $close = $this->matching($open, '(', ')');
        $type = $open + 1;
        $depth = 0;
        for ($j = $open + 1; $j < $close; $j++) {
            $name = $this->name($j);
            if (in_array($name, ['(', '[', '{', 'T_ATTRIBUTE'], true)) {
                $depth++;
            } elseif (in_array($name, [')', ']', '}'], true)) {
                $depth--;
            } elseif ($depth === 0 && $name === ',') {
                $type = $j + 1;
                if ($j + 1 === $close) {
                    $this->issue($j, 'trailing comma in parameter list');
                }
            } elseif ($depth === 0 && $name === 'T_VARIABLE' && $type >= 0) {
                if (in_array($this->name($type), ['T_PUBLIC', 'T_PROTECTED', 'T_PRIVATE'], true)) {
                    $this->issue($type, 'constructor property promotion');
                }
                $this->flagUnion($type, $j, 'parameter type');
                $type = -1;
            }
        }
        $colon = $close + 1;
        if ($this->name($colon) === 'T_USE') {
            $colon = $this->matching($this->find($colon, ['(']), '(', ')') + 1;
        }
        if ($this->name($colon) === ':') {
            $this->flagUnion($colon + 1, $this->find($colon, ['{', ';', 'T_DOUBLE_ARROW']), 'return type', true);
        }
    }

    private function flagUnion(int $from, int $to, string $where, bool $isReturn = false): void
    {
        for ($j = $from; $j < $to; $j++) {
            $text = strtolower($this->code[$j]['text']);
            $isJoin = $text === '|' || ($this->isReference($j) && in_array($this->name($j + 1), NAMES, true));
            if ($isJoin) {
                $this->issue($j, ($text === '|' ? 'union ' : 'intersection ') . $where);
                return;
            }
            if ($text === 'mixed' || ($isReturn && in_array($text, ['static', 'never'], true))) {
                $this->issue($j, "$text $where");
            }
        }
    }

    private function isReference(int $index): bool
    {
        return ($this->code[$index]['text'] ?? '') === '&';
    }

    private function hasBetween(int $from, int $to, string $name): bool
    {
        for ($j = $from; $j <= $to; $j++) {
            if ($this->name($j) === $name) {
                return true;
            }
        }
        return false;
    }

    private function issue(int $index, string $feature): void
    {
        $this->issues[] = ['line' => $this->code[$index]['line'] ?? 0, 'feature' => $feature];
    }

    private function find(int $from, array $names): int
    {
        $count = count($this->code);
        while ($from < $count && !in_array($this->name($from), $names, true)) {
            $from++;
        }
        return min($from, $count - 1);
    }

    private function matching(int $index, string $open = '{', string $close = '}'): int
    {
        $depth = 0;
        for ($count = count($this->code); $index < $count; $index++) {
            $name = $this->name($index);
            $isOpen = $name === $open
                || ($open === '{' && in_array($name, ['T_CURLY_OPEN', 'T_DOLLAR_OPEN_CURLY_BRACES'], true));
            if ($isOpen) {
                $depth++;
            } elseif ($name === $close && --$depth === 0) {
                return $index;
            }
        }
        return $count - 1;
    }

    private function endOffset(int $index): int
    {
        return $this->code[$index]['offset'] + strlen($this->code[$index]['text']);
    }

    private function join(int $from, int $to, string $glue = ' '): string
    {
        return implode($glue, array_column(array_slice($this->code, $from, max(0, $to - $from)), 'text'));
    }
}

$request = json_decode(stream_get_contents(STDIN), true);
$result = [];
foreach ($request['files'] as $file) {
    $source = file_get_contents($file);
    if ($source === false) {
        fwrite(STDERR, "Cannot read $file\n");
        exit(2);
    }
    $result[$file] = (new Inspector($source, $request['functions'], $request['classes']))->run();
}
echo json_encode($result ?: new stdClass(), JSON_INVALID_UTF8_SUBSTITUTE);
