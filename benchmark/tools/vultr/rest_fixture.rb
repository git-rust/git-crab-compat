require 'json'
require 'net/http'
require_relative 'project_accounts'
require_relative 'rest_seed'

class RestFixture
  HEADERS = %w[content-type link location x-page x-per-page x-next-page x-prev-page x-total x-total-pages].freeze
  LIMIT = 256 * 1024
  SEED_STAGES = %w[seed-accounts seed-actors seed-empty seed-group seed-project seed-grant
                   seed-flags seed-git seed-push seed-refs seed-ci].freeze
  OBSERVER_STAGES = %w[observer-owner observer-project observer-reporter observer-outsider observer-tags
                       observer-pipelines observer-children observer-mrs observer-comments observer-refs].freeze

  class UniqueFields < Hash
    def []=(key, value)
      raise JSON::ParserError if key?(key)
      super
    end
  end

  # Older json versions rely on []=, newer ones may merge keys before object_class runs.
  STRICT_JSON = { object_class: UniqueFields, allow_duplicate_key: false }.freeze
  REJECTS_DUPLICATES = begin
    JSON.parse('{"a":1,"a":2}', **STRICT_JSON)
    false
  rescue JSON::ParserError
    true
  end

  def initialize(side, seed, observer, path: nil, plan: '/inputs/rest_plan.json')
    root = { 'ce' => '/etc/gitlab', 'forge' => '/lab' }.fetch(side)
    @side, @seed, @observer = side, seed, observer
    @path, @plan = path || "#{root}/.rest-fixture.json", plan
  end

  def cli(phase, *args)
    @failure = 'fail-read'
    raise unless REJECTS_DUPLICATES
    case phase
    when 'seed'
      @failure = 'fail-seed'
      raise unless args.empty?
      puts seed
    when 'read'
      puts read(*args)
    when 'user'
      @failure = 'fail-user'
      puts user(*args)
    when 'git'
      @failure = 'fail-git'
      puts git(*args)
    when 'finish'
      @failure = 'fail-finish'
      raise unless args.empty?
      state = load_state
      begin
        observe(state)
      ensure
        File.unlink(@path)
      end
      puts 'ready'
    else raise
    end
  rescue StandardError
    warn @failure
    exit 1
  end

  private

  def observe(state)
    phase = @failure
    @failure = 'fail-observer'
    valid = @observer.check(@side, state) do |stage|
      @failure = OBSERVER_STAGES.find { |code| code.eql?(stage) } || 'fail-observer'
    end
    raise unless valid.equal?(true)
    @failure = phase
    valid
  end

  def seed
    File.open(@path, 'wx', 0o600) do |file|
      state = @seed.create(@side) do |stage|
        @failure = SEED_STAGES.find { |code| code.eql?(stage) } || 'fail-seed'
      end
      @failure = 'fail-seed'
      project, commit = state.values_at('project', 'commit')
      raise unless project.is_a?(Integer) && project.positive? && /\A[0-9a-f]{40}\z/.match?(commit)
      observe(state)
      file.write(JSON.generate(state))
      JSON.generate(project: project, commit: commit)
    rescue StandardError
      File.unlink(@path)
      raise
    end
  end

  def load_state
    File.open(@path, File::RDONLY | File::NOFOLLOW) do |file|
      stat = file.stat
      raise unless stat.file? && stat.owned? && stat.nlink == 1 && (stat.mode & 0o777) == 0o600
      JSON.parse(file.read, **STRICT_JSON)
    end
  end

  def read(role, method, target)
    raise unless %w[reporter outsider anonymous].include?(role) && %w[GET HEAD].include?(method)
    raise unless target.start_with?('/api/v4/') && !target.match?(/\s|#|\.\./)
    plan = File.open(@plan, File::RDONLY | File::NOFOLLOW) { |file| JSON.parse(file.read) }
    raise unless plan.is_a?(Array) && plan.include?([role, method, target])

    state = load_state
    tokens = state.fetch('tokens')
    token = tokens.fetch(role) unless role == 'anonymous'
    observed_read(state, method, target, token) do |response|
      body = response.fetch(:body)
      raise unless method == 'HEAD' || body.is_a?(Hash) || body.is_a?(Array)
      response
    end
  end

  def user(operation)
    raise unless %w[names identity list known absent].include?(operation)
    state = load_state
    names = RestSeed.user_names(*state.fetch('names').values_at('owner', 'absent'))
    owner = state.fetch('ids').fetch('owner')
    raise unless owner.is_a?(Integer) && owner.positive?
    token = state.fetch('tokens').fetch('owner')
    raise unless token.is_a?(String) && token.match?(/\A\S+\z/)
    target = case operation
             when 'names'
               observe(state)
               return safe_json(state, names)
             when 'identity' then '/api/v4/user'
             when 'list' then '/api/v4/users'
             when 'known' then "/api/v4/users?username=#{names.fetch('owner')}"
             when 'absent' then "/api/v4/users?username=#{names.fetch('absent')}"
             end
    observed_read(state, 'GET', target, token) do |response|
      body = user_body(operation, response.fetch(:body), owner)
      { status: response.fetch(:status), body: body, transport: true }
    end
  end

  def user_body(operation, body, owner)
    return if operation == 'list'
    if operation == 'identity'
      raise unless body.is_a?(Hash) && body['id'].eql?(owner)
      body = [body]
    end
    return unless body.is_a?(Array)
    rows = body.map do |row|
      return unless row.is_a?(Hash)
      username = row['username']
      return unless username.is_a?(String) && username.match?(/\A[0-9A-Za-z_.-]{1,255}\z/)
      { username: username }
    end
    operation == 'identity' ? rows.first : rows
  end

  def observed_read(state, method, target, token)
    begin
      response = exchange(method, target, token)
    ensure
      valid = observe(state)
    end
    safe_json(state, yield(response).merge(fixture_ok: valid, effects: []))
  end

  def safe_json(state, value)
    output = JSON.generate(value)
    raise if state.fetch('tokens').values.any? { |key| output.include?(key) }
    output
  end

  def git(operation)
    raise unless %w[tool refs clone].include?(operation)
    state = load_state
    token = state.fetch('tokens').fetch('reporter')
    raise unless token.is_a?(String) && token.match?(/\A\S+\z/)
    begin
      identity = exchange('GET', '/api/v4/user', token)
      actor = identity.fetch(:body)
      raise unless identity[:status] == 200 && RestSeed.id(actor).eql?(state.fetch('ids').fetch('reporter'))
      raise unless actor['state'] == 'active' && actor.fetch('is_admin', false) == false
      names = RestSeed.user_names(*state.fetch('names').values_at('owner', 'absent'))
      username = names.fetch('owner').delete_suffix('owner') + 'reporter'
      raise unless actor['username'] == username
      result = RestSeed.git_probe(@side, operation, username, token)
    ensure
      observe(state)
    end
    safe_json(state, result)
  end

  def exchange(method, target, token)
    http = Net::HTTP.new('127.0.0.1', ProjectAccounts::PORTS.fetch(@side), nil)
    http.open_timeout = http.read_timeout = 12
    http.max_retries = 0
    head = method == 'HEAD'
    request = (head ? Net::HTTP::Head : Net::HTTP::Get).new(target, 'Accept-Encoding' => 'identity')
    request['Host'] = @side == 'ce' ? '127.0.0.1:3457' : '127.0.0.1:18450'
    request['Accept'] = 'application/json'
    request['Private-Token'] = token if token
    result = nil
    http.request(request) do |response|
      headers = {}
      HEADERS.each do |name|
        values = response.get_fields(name)
        headers[name] = values.one? ? values.first : values if values
      end
      raw = ''.b
      response.read_body do |chunk|
        raise if raw.bytesize + chunk.bytesize > LIMIT
        raw << chunk
      end
      raise if head && !raw.empty?
      body = JSON.parse(raw, **STRICT_JSON) unless head
      result = { status: Integer(response.code), headers: headers, body: body, transport: true }
    end
    result
  end
end

if $PROGRAM_NAME == __FILE__
  begin
    require_relative 'rest_observer'
    RestFixture.new(ARGV.shift, RestSeed, RestObserver).cli(*ARGV)
  rescue StandardError, LoadError
    abort 'fail-read'
  end
end
