require 'json'
require 'net/http'
require_relative 'project_accounts'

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
    begin
      response = exchange(method, target, token)
    ensure
      valid = observe(state)
    end
    output = JSON.generate(response.merge(fixture_ok: valid, effects: []))
    raise if tokens.values.any? { |key| output.include?(key) }
    output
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
      raise unless head || body.is_a?(Hash) || body.is_a?(Array)
      result = { status: Integer(response.code), headers: headers, body: body, transport: true }
    end
    result
  end
end

if $PROGRAM_NAME == __FILE__
  begin
    require_relative 'rest_seed'
    require_relative 'rest_observer'
    RestFixture.new(ARGV.shift, RestSeed, RestObserver).cli(*ARGV)
  rescue StandardError, LoadError
    abort 'fail-read'
  end
end
